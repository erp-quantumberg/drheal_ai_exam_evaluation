"""Private, ordered page images for native Drheal Assessment Result answer sheets."""

import io
import json
import hashlib
import uuid

import frappe
from frappe.utils import cint
from frappe.utils.file_manager import save_file

from .documents import read_upload, validate_upload
from .llm import ProviderError

PREPROCESSING_FIELDS = (
	"custom_ai_preprocessed_pages",
	"custom_ai_preprocessing_status",
	"custom_ai_preprocessing_error",
)


def _require_preprocessing_fields():
	missing = [field for field in PREPROCESSING_FIELDS if not frappe.db.has_column("Drheal Assessment Result", field)]
	if missing:
		frappe.throw(
			"Drheal Assessment Result is missing answer-sheet preprocessing fields. "
			f"Run `bench --site {frappe.local.site} migrate`, then reload this page."
		)


def enqueue_assessment_result_preprocessing(result_name):
	"""Queue preview generation without re-running question extraction or grading."""
	_require_preprocessing_fields()
	result = frappe.get_doc("Drheal Assessment Result", result_name)
	if not result.custom_answer_sheet:
		frappe.throw("Attach an answer sheet before generating page previews.")
	status = result.get("custom_ai_preprocessing_status")
	if status in ("Queued", "Processing"):
		return {"status": status.lower(), "result": result_name}
	job_id = f"qai_answer_preview_{uuid.uuid4().hex}"
	frappe.db.set_value("Drheal Assessment Result", result_name, {
		"custom_ai_preprocessing_status": "Queued",
		"custom_ai_preprocessing_error": None,
	}, update_modified=False)
	try:
		frappe.enqueue(
			"drheal_ai_exam_evaluation.services.exam_evaluation.preprocessing.process_assessment_result_previews",
			queue="default",
			timeout=900,
			job_id=job_id,
			enqueue_after_commit=True,
			result_name=result_name,
		)
	except Exception as exc:
		message = f"Could not queue page previews: {type(exc).__name__}: {str(exc)[:800]}"
		frappe.db.set_value("Drheal Assessment Result", result_name, {
			"custom_ai_preprocessing_status": "Failed",
			"custom_ai_preprocessing_error": message,
		}, update_modified=False)
		frappe.throw(message)
	return {"status": "queued", "result": result_name, "job_id": job_id}


def process_assessment_result_previews(result_name):
	"""Background entry point for existing and newly uploaded answer sheets."""
	_require_preprocessing_fields()
	frappe.db.set_value("Drheal Assessment Result", result_name, {
		"custom_ai_preprocessing_status": "Processing",
		"custom_ai_preprocessing_error": None,
	}, update_modified=False)
	try:
		pages = preprocess_assessment_result(result_name)
		return {"status": "completed", "result": result_name, "pages": len(pages)}
	except Exception as exc:
		message = f"{type(exc).__name__}: {str(exc)[:1200]}"
		frappe.db.set_value("Drheal Assessment Result", result_name, {
			"custom_ai_preprocessing_status": "Failed",
			"custom_ai_preprocessing_error": message,
		}, update_modified=False)
		frappe.logger("drheal_ai_exam_evaluation_education").error({
			"event": "answer_sheet_preview_preprocessing_failed",
			"result": result_name,
			"error_type": type(exc).__name__,
		})
		raise


def _dpi():
	value = cint(frappe.conf.get("ai_education_preprocess_dpi") or 150)
	return max(72, min(200, value))


def preprocess_assessment_result(result_name, force=False):
	"""Render each scanned PDF page or image and attach private JPEG pages."""
	_require_preprocessing_fields()
	result = frappe.get_doc("Drheal Assessment Result", result_name)
	if not result.custom_answer_sheet:
		raise ProviderError("Attach an answer sheet before preprocessing.")
	try:
		manifest = json.loads(result.get("custom_ai_preprocessed_pages") or "[]")
	except (TypeError, ValueError):
		manifest = []
	data, filename, mime = read_upload(file_url=result.custom_answer_sheet)
	source_hash = hashlib.sha256(data).hexdigest()
	if manifest and manifest[0].get("source_hash") == source_hash and not force:
		frappe.db.set_value("Drheal Assessment Result", result_name, {
			"custom_ai_preprocessing_status": "Completed",
			"custom_ai_preprocessing_error": None,
		}, update_modified=False)
		return manifest
	extension, _ = validate_upload(filename, data, mime)
	if extension not in {".pdf", ".png", ".jpg", ".jpeg", ".webp"}:
		raise ProviderError("Answer sheets must be PDF, PNG, JPG, JPEG, or WEBP files.")
	try:
		import fitz
		from PIL import Image
	except ImportError as exc:
		raise ProviderError("PyMuPDF and Pillow are required to preprocess answer sheets.") from exc

	images = []
	if extension == ".pdf":
		with fitz.open(stream=data, filetype="pdf") as document:
			if not document.page_count:
				raise ProviderError("The uploaded PDF contains no pages.")
			for index, page in enumerate(document, start=1):
				pixmap = page.get_pixmap(dpi=_dpi(), alpha=False)
				images.append((index, Image.open(io.BytesIO(pixmap.tobytes("png"))).convert("RGB")))
	else:
		with Image.open(io.BytesIO(data)) as image:
			if getattr(image, "n_frames", 1) > 1:
				for index in range(image.n_frames):
					image.seek(index)
					images.append((index + 1, image.convert("RGB").copy()))
			else:
				images.append((1, image.convert("RGB").copy()))

	pages = []
	for page_number, image in images:
		buffer = io.BytesIO()
		image.save(buffer, format="JPEG", quality=88, optimize=True, progressive=True)
		jpeg = buffer.getvalue()
		file_doc = save_file(
			f"{result_name}-page-{page_number:04d}.jpg",
			jpeg,
			"Drheal Assessment Result",
			result_name,
			is_private=1,
		)
		pages.append({
			"page_number": page_number,
			"file_url": file_doc.file_url,
			"width": image.width,
			"height": image.height,
			"source_hash": source_hash,
			"status": "Completed",
		})
	frappe.db.set_value("Drheal Assessment Result", result_name, {
		"custom_ai_preprocessed_pages": json.dumps(pages),
		"custom_ai_preprocessing_status": "Completed",
		"custom_ai_preprocessing_error": None,
	}, update_modified=False)
	return pages


def get_page_bytes(file_url):
	data, filename, mime = read_upload(file_url=file_url)
	validate_upload(filename, data, mime)
	return data
