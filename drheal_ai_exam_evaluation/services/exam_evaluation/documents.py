"""Document reading, OCR fallback, normalisation and chunking."""

import hashlib
import io
import mimetypes
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

import frappe
from pypdf import PdfReader, PdfWriter

from .gemini import GeminiError, generate_content, inline_part
from .settings import get_chunk_overlap_tokens, get_chunk_token_target, get_max_file_size_mb

IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp"}
ALLOWED_EXTENSIONS = {
	".pdf": "application/pdf",
	".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
	".txt": "text/plain",
	".png": "image/png",
	".jpg": "image/jpeg",
	".jpeg": "image/jpeg",
	".webp": "image/webp",
}
SCANNED_PAGE_MIN_CHARS = 30

OCR_PROMPT = (
	"Transcribe every visible word on this page in reading order, preserving line breaks. "
	"Do not summarise, translate, or add commentary. If nothing is legible, reply with an empty string."
)


def content_hash(data):
	if isinstance(data, str):
		data = data.encode("utf-8")
	return hashlib.sha256(data).hexdigest()


def get_file_document(file_url):
	"""Resolve and permission-check a Frappe attachment by its file URL."""

	if not file_url:
		frappe.throw("Please attach a file first.")
	name = frappe.db.get_value("File", {"file_url": file_url}, "name")
	if not name:
		frappe.throw("The attached file record could not be found.")
	file_doc = frappe.get_doc("File", name)
	if not file_doc.has_permission("read"):
		frappe.throw("You do not have permission to access this file.", frappe.PermissionError)
	if file_doc.is_folder:
		frappe.throw("A folder cannot be used as a document upload.")
	return file_doc


def read_upload(file_url=None, file_path=None, file_name=None):
	"""Return ``(bytes, file_name, mime_type)`` from an attachment or a local path."""

	if file_path:
		with open(file_path, "rb") as file_handle:
			data = file_handle.read()
		file_name = file_name or os.path.basename(file_path)
	else:
		file_doc = get_file_document(file_url)
		data = file_doc.get_content()
		if isinstance(data, str):
			data = data.encode("utf-8")
		file_name = file_doc.file_name
	mime_type = mimetypes.guess_type(file_name or "")[0] or "application/octet-stream"
	return data, file_name or "upload", mime_type


def validate_upload(file_name, data, mime_type=None):
	"""Validate extension, MIME type, magic bytes and size before processing."""

	extension = os.path.splitext((file_name or "").lower())[1]
	if extension not in ALLOWED_EXTENSIONS:
		frappe.throw(
			"Unsupported file type. Allowed: PDF, DOCX, TXT, PNG, JPG and WEBP."
		)

	max_bytes = get_max_file_size_mb() * 1024 * 1024
	if len(data) > max_bytes:
		frappe.throw(f"File is larger than the {get_max_file_size_mb()} MB limit.")
	if not data:
		frappe.throw("The uploaded file is empty.")

	expected = ALLOWED_EXTENSIONS[extension]
	if mime_type and mime_type not in (expected, "application/octet-stream"):
		# Browsers can report generic or vendor-specific MIME values; magic bytes below are
		# the authoritative check.
		pass

	magic_ok = {
		".pdf": data.startswith(b"%PDF"),
		".docx": data.startswith(b"PK\x03\x04"),
		".png": data.startswith(b"\x89PNG\r\n\x1a\n"),
		".jpg": data.startswith(b"\xff\xd8\xff"),
		".jpeg": data.startswith(b"\xff\xd8\xff"),
		".webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP",
		".txt": True,
	}[extension]
	if not magic_ok:
		frappe.throw("File content does not match its extension.")
	return extension, expected


def normalize_text(text):
	"""Normalise unicode, line endings and whitespace while keeping page structure."""

	if not isinstance(text, str):
		text = str(text)
	text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
	text = "".join(char for char in text if char == "\n" or char == "\t" or ord(char) >= 32)
	text = re.sub(r"[ \t]+", " ", text)
	text = re.sub(r" *\n *", "\n", text)
	text = re.sub(r"\n{3,}", "\n\n", text)
	text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)
	return text.strip()


def _ocr(data, mime_type):
	if not data:
		return ""
	return normalize_text(generate_content(OCR_PROMPT, inline_part(data, mime_type)))


def _extract_pdf(data, use_ocr):
	reader = PdfReader(io.BytesIO(data))
	pages = []
	for index, page in enumerate(reader.pages, start=1):
		text = ""
		try:
			text = page.extract_text() or ""
		except Exception as exc:  # A damaged page should still be attempted via OCR.
			frappe.logger("drheal_ai_exam_evaluation_education").warning(
				{"event": "pdf_page_extraction_failed", "page": index, "error": str(exc)[:300]}
			)
		if len(text.strip()) < SCANNED_PAGE_MIN_CHARS and use_ocr:
			writer = PdfWriter()
			writer.add_page(page)
			buffer = io.BytesIO()
			writer.write(buffer)
			ocr_text = _ocr(buffer.getvalue(), "application/pdf")
			if len(ocr_text.strip()) > len(text.strip()):
				text = ocr_text
		pages.append({"page_number": index, "text": normalize_text(text), "ocr_used": use_ocr})
	return pages


def _extract_docx(data):
	with zipfile.ZipFile(io.BytesIO(data)) as archive:
		xml_data = archive.read("word/document.xml")
	root = ET.fromstring(xml_data)
	namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
	lines = []
	for paragraph in root.iter(f"{namespace}p"):
		values = [node.text or "" for node in paragraph.iter(f"{namespace}t")]
		line = "".join(values).strip()
		if line:
			lines.append(line)
	return [{"page_number": 1, "text": normalize_text("\n".join(lines)), "ocr_used": False}]


def extract_document_text(
	file_url=None,
	file_path=None,
	file_name=None,
	mime_type=None,
	use_ocr=True,
):
	"""Extract normalised text with page references from PDF, DOCX, TXT or images."""

	data, file_name, detected_mime = read_upload(file_url, file_path, file_name)
	extension, expected_mime = validate_upload(file_name, data, mime_type or detected_mime)

	if extension == ".pdf":
		pages = _extract_pdf(data, use_ocr)
	elif extension == ".docx":
		pages = _extract_docx(data)
	elif extension == ".txt":
		text = data.decode("utf-8", errors="replace")
		pages = [{"page_number": 1, "text": normalize_text(text), "ocr_used": False}]
	else:
		pages = [
			{
				"page_number": 1,
				"text": _ocr(data, expected_mime),
				"ocr_used": True,
			}
		]

	text = "\n\n".join(
		f"[Page {page['page_number']}]\n{page['text']}" for page in pages if page["text"]
	)
	return {
		"pages": pages,
		"text": text,
		"full_text": "\n\n".join(page["text"] for page in pages if page["text"]),
		"file_name": file_name,
		"mime_type": expected_mime,
		"content_hash": content_hash(data),
		"used_ocr": any(page.get("ocr_used") and page["text"] for page in pages),
	}


def estimate_tokens(text):
	"""Approximate token count without any network-dependent tokenizer download."""

	if not text:
		return 0
	words = len(re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE))
	return max(1, int(round(words * 0.78)))


def split_document_into_chunks(extracted, token_target=None, overlap_tokens=None):
	"""Split extracted text into overlapping ~800-1000 token chunks."""

	if isinstance(extracted, str):
		extracted = {"full_text": extracted, "pages": [{"page_number": 1, "text": extracted}]}

	pages = extracted.get("pages") or [{"page_number": 1, "text": extracted.get("full_text", "")}]
	target = token_target or get_chunk_token_target()
	overlap = overlap_tokens if overlap_tokens is not None else get_chunk_overlap_tokens()
	overlap = min(overlap, max(1, target // 3))

	segments = []
	for page in pages:
		page_number = page.get("page_number", 1)
		paragraphs = re.split(r"\n\s*\n", page.get("text", ""))
		current = ""
		for paragraph in paragraphs:
			candidate = f"{current}\n\n{paragraph}".strip() if current else paragraph.strip()
			if not candidate:
				continue
			if estimate_tokens(candidate) > target and current:
				segments.append((current, page_number))
				current = paragraph.strip()
			else:
				current = candidate
		if current:
			segments.append((current, page_number))

	chunks = []
	carry = ""
	carry_page = segments[0][1] if segments else 1
	for text, page_number in segments:
		words = text.split()
		start = 0
		while start < len(words):
			budget = max(1, target - estimate_tokens(carry))
			piece = words[start : start + budget]
			if not piece:
				break
			body = " ".join(piece)
			combined = f"{carry}\n\n{body}".strip() if carry else body
			if combined.strip():
				chunks.append(
					{
						"chunk_index": len(chunks) + 1,
						"content": normalize_text(combined),
						"page_number": carry_page if carry else page_number,
						"token_count": estimate_tokens(combined),
					}
				)
			start += budget
			tail_words = " ".join(words[max(0, start - int(overlap * 1.3)) : start]).split()
			carry = " ".join(tail_words[-overlap:]) if overlap else ""
			carry_page = page_number

	return chunks


def redact_header(data, mime_type, fraction=0.06):
	"""Whiten the top of an image so employee identifying headers are not sent to Gemini."""

	from PIL import Image, ImageDraw

	image = Image.open(io.BytesIO(data))
	image = image.convert("RGB")
	width, height = image.size
	draw = ImageDraw.Draw(image)
	draw.rectangle((0, 0, width, max(1, int(height * fraction))), fill="white")
	buffer = io.BytesIO()
	image.save(buffer, format="PNG")
	return buffer.getvalue(), "image/png"


__all__ = [
	"GeminiError",
	"content_hash",
	"extract_document_text",
	"get_file_document",
	"normalize_text",
	"read_upload",
	"redact_header",
	"split_document_into_chunks",
	"validate_upload",
]
