"""Employee-oriented model question paper generation for the Desk page."""

import json
import math
import random
import re
import uuid
import base64
import io
import os
import zipfile
from html import escape

import frappe
from frappe.utils import cint, flt, now
from frappe.utils.file_manager import save_file

from .documents import content_hash, extract_document_text, get_file_document, normalize_text, read_upload, validate_upload
from .llm import ProviderError, generate_json
from .native_workflow import _extract_file_text, _normalize_question_type
from .permissions import check_doc, check_doctype, require_roles, require_user

QUESTION_TYPES = ["MCQ", "Multiple choice", "Fill in the blanks", "Short answer", "Long answer", "Numerical"]
DIFFICULTIES = ["Easy", "Medium", "Hard"]


def _require_generator_role():
	require_roles("HR User", "HR Manager", "Exam Controller", "Head Examiner")

MODEL_PAPER_SCHEMA = {
	"type": "OBJECT",
	"properties": {
		"questions": {
			"type": "ARRAY",
			"items": {
				"type": "OBJECT",
				"properties": {
					"question_text": {"type": "STRING"},
					"diagram": {"type": "STRING"},
				},
				"required": ["question_text"],
			},
		},
	},
	"required": ["questions"],
}

MODEL_ANSWER_SCHEMA = {
	"type": "OBJECT",
	"properties": {
		"answers": {
			"type": "ARRAY",
			"items": {
				"type": "OBJECT",
				"properties": {
					"question_number": {"type": "STRING"},
					"model_answer": {"type": "STRING"},
					"marking_points": {"type": "ARRAY", "items": {"type": "STRING"}},
					"diagram": {"type": "STRING"},
				},
				"required": ["question_number", "model_answer"],
			},
		},
	},
	"required": ["answers"],
}


def _json_arg(value, label):
	if isinstance(value, str):
		try:
			return frappe.parse_json(value)
		except Exception as exc:
			frappe.throw(f"{label} must be valid JSON.")
	return value


def _difficulty_targets(question_count, distribution):
	values = {name: cint((distribution or {}).get(name.lower())) for name in DIFFICULTIES}
	if any(value < 0 or value > 100 for value in values.values()) or sum(values.values()) != 100:
		frappe.throw("Easy, Medium, and Hard difficulty percentages must total 100%.")
	raw = {name: question_count * value / 100 for name, value in values.items()}
	targets = {name: math.floor(count) for name, count in raw.items()}
	remaining = question_count - sum(targets.values())
	for name in sorted(DIFFICULTIES, key=lambda item: raw[item] - targets[item], reverse=True)[:remaining]:
		targets[name] += 1
	return values, targets


def _normalize_question_difficulties(question_count, values):
	values = _json_arg(values, "Per-question difficulty") or {}
	if not isinstance(values, dict):
		frappe.throw("Per-question difficulty selections must be an object.")
	result = {}
	levels = {name.casefold(): name for name in DIFFICULTIES}
	for raw_number, raw_level in values.items():
		number = str(raw_number).strip()
		if not number.isdigit() or not 1 <= int(number) <= question_count:
			frappe.throw(f"Question difficulty selection has an invalid question number: {number}.")
		level = levels.get(str(raw_level).strip().casefold())
		if not level:
			frappe.throw(f"Question {number} difficulty must be Easy, Medium, or Hard.")
		result[str(int(number))] = level
	return result


def _number_ranges(numbers):
	if not numbers:
		return ""
	ranges = []
	start = previous = numbers[0]
	for number in numbers[1:]:
		if number == previous + 1:
			previous = number
			continue
		ranges.append(str(start) if start == previous else f"{start}-{previous}")
		start = previous = number
	ranges.append(str(start) if start == previous else f"{start}-{previous}")
	return ", ".join(ranges)


def get_generator_dashboard(employee_group=None, assessment_plan=None):
	require_user()
	for doctype in ("Employee Group", "Drheal Assessment Plan", "Drheal Model Question Paper"):
		if doctype == "Drheal Model Question Paper":
			check_doctype(doctype, "read")
		else:
			check_doctype(doctype, "read")
	plans = frappe.get_list(
		"Drheal Assessment Plan",
		fields=["name", "assessment_name", "employee_group", "department", "maximum_assessment_score", "custom_question_paper", "custom_generated_model_paper", "custom_question_count"],
		order_by="modified desc", limit_page_length=500,
	)
	completed_papers = frappe.get_list(
		"Drheal Model Question Paper", filters={"status": "Completed"},
		fields=["name", "paper_title", "assessment_plan", "employee_group", "generated_file"],
		order_by="modified desc", limit_page_length=5000,
	)
	file_names = {}
	for item in completed_papers:
		if item.generated_file:
			file_names[item.name] = (item.generated_file.rsplit("/", 1)[-1] or "").casefold()
	for plan in plans:
		used_urls = {url for url in (plan.custom_generated_model_paper, plan.custom_question_paper) if url}
		used_name = None
		if plan.custom_question_paper:
			used_file = frappe.db.get_value("File", {"file_url": plan.custom_question_paper}, "file_name")
			used_name = (used_file or plan.custom_question_paper.rsplit("/", 1)[-1]).casefold()
		current = next((
			item for item in completed_papers
			if item.assessment_plan == plan.name and (
				item.generated_file in used_urls
				or (used_name and (file_names.get(item.name) == used_name or used_name.startswith(item.name.casefold() + "-")))
			)
		), None)
		plan["current_model_paper"] = current
	return {
		"employee_groups": frappe.get_list(
			"Employee Group", fields=["name", "employee_group_name"],
			order_by="employee_group_name asc", limit_page_length=500,
		),
		"assessment_plans": plans,
		"recent_papers": frappe.get_list(
			"Drheal Model Question Paper",
			filters={**({"employee_group": employee_group} if employee_group else {}), **({"assessment_plan": assessment_plan} if assessment_plan else {})},
			fields=["name", "paper_title", "assessment_plan", "employee_group", "paper_number", "status", "total_marks", "question_count", "generated_file", "answer_file", "modified"],
			order_by="modified desc", limit_page_length=20,
		),
	}


def generate_model_papers(assessment_plan, syllabus_file=None, paper_count=1, question_count=10,
		duration_minutes=60, question_types=None, difficulty_distribution=None, question_type_counts=None,
		question_type_marks=None, syllabus_files=None, question_difficulties=None):
	_require_generator_role()
	plan = check_doc(frappe.get_doc("Drheal Assessment Plan", assessment_plan), "read")
	if not plan.employee_group:
		frappe.throw("Select an Employee Group on the Assessment Plan first.")
	syllabus_files = _json_arg(syllabus_files, "Syllabus files") if syllabus_files else []
	if isinstance(syllabus_files, str):
		syllabus_files = [syllabus_files]
	if not isinstance(syllabus_files, list):
		frappe.throw("Syllabus files must be a list of uploaded files.")
	if syllabus_file and syllabus_file not in syllabus_files:
		syllabus_files.insert(0, syllabus_file)
	syllabus_files = list(dict.fromkeys(str(item) for item in syllabus_files if item))
	if not syllabus_files:
		frappe.throw("Upload at least one syllabus file.")
	total_marks = flt(plan.maximum_assessment_score)
	if total_marks <= 0:
		frappe.throw("The Assessment Plan must have a positive Maximum Assessment Score.")
	paper_count, question_count = cint(paper_count), cint(question_count)
	duration_minutes = cint(duration_minutes)
	if not 1 <= paper_count <= 10:
		frappe.throw("Generate between 1 and 10 question papers at a time.")
	if not 1 <= question_count <= 50:
		frappe.throw("Question count must be between 1 and 50.")
	if not 1 <= duration_minutes <= 480:
		frappe.throw("Duration must be between 1 and 480 minutes.")
	question_types = _json_arg(question_types, "Question types") or []
	if not isinstance(question_types, list):
		frappe.throw("Select one or more question types.")
	question_types = list(dict.fromkeys(str(item) for item in question_types if str(item) in QUESTION_TYPES))
	if not question_types:
		frappe.throw("Select one or more supported question types.")
	question_type_counts = _json_arg(question_type_counts, "Question type distribution") or {}
	if not isinstance(question_type_counts, dict):
		frappe.throw("Question type distribution must be an object.")
	type_counts = {name: cint(question_type_counts.get(name)) for name in QUESTION_TYPES}
	if any(value < 0 for value in type_counts.values()):
		frappe.throw("Question type counts cannot be negative.")
	if not any(type_counts.values()):
		base, remainder = divmod(question_count, len(question_types))
		type_counts = {name: base + (index < remainder) for index, name in enumerate(question_types)}
	type_counts = {name: count for name, count in type_counts.items() if count > 0}
	if sum(type_counts.values()) != question_count:
		frappe.throw("The question type counts must add up to Number of Questions.")
	if any(name not in question_types for name in type_counts):
		frappe.throw("Question counts were provided for a type that was not selected.")
	question_type_marks = _json_arg(question_type_marks, "Marks per question type") or {}
	if not isinstance(question_type_marks, dict):
		frappe.throw("Marks per question type must be an object.")
	type_marks = {}
	for name, count in type_counts.items():
		try:
			marks_each = round(float(question_type_marks.get(name)), 2)
		except (TypeError, ValueError):
			frappe.throw(f"Set marks per question for {name}.")
		if not math.isfinite(marks_each) or marks_each <= 0:
			frappe.throw(f"Marks per {name} question must be positive.")
		type_marks[name] = marks_each
	configured_total = round(sum(type_counts[name] * type_marks[name] for name in type_counts), 2)
	if abs(configured_total - round(total_marks, 2)) > 0.01:
		frappe.throw(f"Marks distribution totals {configured_total:g}; selected Assessment Plan requires {total_marks:g}.")
	difficulty_distribution = _json_arg(difficulty_distribution, "Difficulty distribution") or {}
	if not isinstance(difficulty_distribution, dict):
		frappe.throw("Difficulty distribution must be an object.")
	difficulty_percentages, difficulty_targets = _difficulty_targets(question_count, difficulty_distribution)
	question_difficulties = _normalize_question_difficulties(question_count, question_difficulties)
	for file_url in syllabus_files:
		file_doc = get_file_document(file_url)
		syllabus_data = file_doc.get_content()
		if isinstance(syllabus_data, str):
			syllabus_data = syllabus_data.encode("utf-8")
		extension, _mime = validate_upload(file_doc.file_name, syllabus_data)
		if extension not in {".pdf", ".docx", ".txt"}:
			frappe.throw("Syllabus files must be searchable PDF, DOCX, or TXT files.")
	check_doctype("Drheal Model Question Paper", "create")
	config = {
		"question_types": list(type_counts),
		"question_type_counts": type_counts,
		"question_type_marks": type_marks,
		"difficulty_percentages": difficulty_percentages,
		"difficulty_targets": difficulty_targets,
		"question_difficulties": question_difficulties,
		"paper_count": paper_count,
		"syllabus_files": syllabus_files,
	}
	created = []
	for paper_number in range(1, paper_count + 1):
		paper = frappe.get_doc({
			"doctype": "Drheal Model Question Paper",
			"paper_title": f"{plan.assessment_name or plan.name} - Paper {paper_number}",
			"assessment_plan": plan.name,
			"employee_group": plan.employee_group,
			"department": plan.department,
			"source_syllabus": syllabus_files[0],
			"paper_number": paper_number,
			"status": "Queued",
			"total_marks": total_marks,
			"duration_minutes": duration_minutes,
			"question_count": question_count,
			"question_types": json.dumps({"counts": type_counts, "marks_each": type_marks, "syllabus_files": syllabus_files, "question_difficulties": question_difficulties}),
			"difficulty_distribution": json.dumps(difficulty_percentages),
		}).insert(ignore_permissions=True)
		job_id = f"drheal_model_paper_{uuid.uuid4().hex}"
		frappe.db.set_value(paper.doctype, paper.name, "generation_job_id", job_id, update_modified=False)
		created.append((paper.name, job_id))
	for paper_name, job_id in created:
		try:
			frappe.enqueue(
				"drheal_ai_exam_evaluation.services.exam_evaluation.model_paper.process_model_paper_record",
				queue="default", timeout=1800, job_id=job_id, enqueue_after_commit=True,
				paper_name=paper_name, processing_job_id=job_id, configuration=config,
			)
		except Exception as exc:
			frappe.db.set_value("Drheal Model Question Paper", paper_name, {
				"status": "Failed", "error": f"Could not queue paper: {type(exc).__name__}: {str(exc)[:1000]}",
				"generation_job_id": None,
			}, update_modified=False)
	return {"status": "queued", "papers": [name for name, _job in created]}


def retry_model_paper_generation(paper_name):
	_require_generator_role()
	paper = check_doc(frappe.get_doc("Drheal Model Question Paper", paper_name), "write")
	if paper.status != "Failed":
		frappe.throw("Only failed model question papers can be retried.")
	try:
		distribution = json.loads(paper.question_types or "{}")
		counts = distribution.get("counts", distribution)
		marks = distribution.get("marks_each", {})
		percentages = json.loads(paper.difficulty_distribution or "{}")
		if not isinstance(counts, dict) or not isinstance(marks, dict) or not isinstance(percentages, dict):
			raise ValueError
		percentages = {str(name).lower(): value for name, value in percentages.items()}
		_, targets = _difficulty_targets(cint(paper.question_count), percentages)
	except (TypeError, ValueError, AttributeError) as exc:
		raise ProviderError("The saved question distribution is invalid; create a new paper with a valid distribution.") from exc
	configuration = {
		"question_type_counts": counts,
		"question_type_marks": marks,
		"difficulty_percentages": percentages,
		"difficulty_targets": targets,
		"question_difficulties": distribution.get("question_difficulties") or {},
		"syllabus_files": distribution.get("syllabus_files") or [paper.source_syllabus],
	}
	job_id = f"drheal_model_paper_{uuid.uuid4().hex}"
	frappe.db.set_value(paper.doctype, paper.name, {
		"status": "Queued", "error": None, "generation_job_id": job_id,
	}, update_modified=False)
	try:
		frappe.enqueue(
			"drheal_ai_exam_evaluation.services.exam_evaluation.model_paper.process_model_paper_record",
			queue="default", timeout=1800, job_id=job_id, enqueue_after_commit=True,
			paper_name=paper.name, processing_job_id=job_id, configuration=configuration,
		)
	except Exception as exc:
		message = f"Could not queue paper retry: {type(exc).__name__}: {str(exc)[:1000]}"
		frappe.db.set_value(paper.doctype, paper.name, {
			"status": "Failed", "error": message, "generation_job_id": None,
		}, update_modified=False)
		frappe.throw(message)
	return {"status": "queued", "paper": paper.name}


def _syllabus_text(file_url):
	data, file_name, mime_type = read_upload(file_url=file_url)
	extension, _mime = validate_upload(file_name, data, mime_type)
	if extension == ".txt":
		text = normalize_text(data.decode("utf-8", errors="replace"))
	else:
		text = extract_document_text(file_url=file_url, use_ocr=False).get("full_text", "")
	if not text.strip() and extension == ".pdf":
		text = _extract_file_text(file_url, allowed_extensions={".pdf"}).get("text", "")
	text = normalize_text(text)
	if not text:
		raise ProviderError("No readable text was found in the syllabus. Use a searchable PDF, DOCX, or TXT file.")
	if len(text) > 80000:
		raise ProviderError("The syllabus is too long to process at once. Upload a shorter syllabus or the relevant section.")
	return text


def _syllabus_visual_parts(file_url):
	"""Render syllabus figures as compact vision inputs for paper and key generation."""
	data, file_name, mime_type = read_upload(file_url=file_url)
	extension, _mime = validate_upload(file_name, data, mime_type)
	visuals = []
	from PIL import Image

	def compact_image(image_data):
		with Image.open(io.BytesIO(image_data)) as image:
			image = image.convert("RGB")
			image.thumbnail((192, 192))
			buffer = io.BytesIO()
			image.save(buffer, format="JPEG", quality=80, optimize=True)
			return buffer.getvalue(), "image/jpeg"

	if extension == ".pdf":
		import fitz
		with fitz.open(stream=data, filetype="pdf") as document:
			for page_number, page in enumerate(document, start=1):
				try:
					images = page.get_images(full=True)
					drawings = page.get_drawings()
				except Exception:
					continue
				if not images and len(drawings) < 4:
					continue
				clip = None
				image_rects = [
					rect
					for image in images
					for rect in page.get_image_rects(image[0])
					if rect.get_area() > 0
				]
				if image_rects:
					figure_rect = max(image_rects, key=lambda rect: rect.get_area())
					if figure_rect.get_area() < page.rect.get_area() * 0.9:
						clip = (figure_rect + 12) & page.rect
				pixmap = page.get_pixmap(matrix=fitz.Matrix(1.2, 1.2), clip=clip, alpha=False)
				image_data, image_mime = compact_image(pixmap.tobytes("png"))
				visuals.append((f"Syllabus page {page_number}", image_data, image_mime))
				if len(visuals) >= 1:
					break
	elif extension == ".docx":
		with zipfile.ZipFile(io.BytesIO(data)) as archive:
			for path in sorted(name for name in archive.namelist() if name.startswith("word/media/")):
				image_data = archive.read(path)
				image_ext = os.path.splitext(path)[1].lower()
				mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(image_ext)
				if mime:
					image_data, image_mime = compact_image(image_data)
					visuals.append((f"Syllabus figure {len(visuals) + 1}", image_data, image_mime))
				if len(visuals) >= 1:
					break
	parts = []
	for label, image_data, mime in visuals:
		parts.extend([
			{"text": f"Visual reference: {label}"},
			{"inline_data": {"mime_type": mime, "data": base64.b64encode(image_data).decode("ascii")}},
		])
	return parts


def _syllabus_generation_context(file_url, full_text, max_chars=8000, max_pages=20):
	"""Keep representative syllabus content across pages within modest prompt limits."""
	extracted = extract_document_text(file_url=file_url, use_ocr=False)
	pages = [page for page in extracted.get("pages") or [] if normalize_text(page.get("text") or "")]
	if len(pages) <= 1:
		text = normalize_text((pages[0].get("text") if pages else "") or full_text)
		if len(text) <= max_chars:
			return text
		window = max_chars // 3
		starts = (0, max(0, (len(text) - window) // 2), max(0, len(text) - window))
		return "\n\n[...middle excerpts... ]\n\n".join(text[start : start + window] for start in starts)
	stride = max(1, math.ceil(len(pages) / max_pages))
	selected = pages[::stride][:max_pages]
	if pages[-1] not in selected and len(selected) < max_pages:
		selected.append(pages[-1])
	per_page = max(200, max_chars // max(1, len(selected)))
	return "\n\n".join(
		f"[Page {page.get('page_number', '')}]\n{normalize_text(page.get('text') or '')[:per_page]}"
		for page in selected
	)


def _balance_difficulty_distribution(questions, targets):
	"""Match the requested counts and flag AI difficulty relabels for review."""
	counts = {name: sum(question["difficulty"] == name for question in questions) for name in DIFFICULTIES}
	for target in DIFFICULTIES:
		while counts[target] < cint(targets.get(target)):
			surplus = next((name for name in DIFFICULTIES if counts[name] > cint(targets.get(name))), None)
			if not surplus:
				return
			# Select from the end so earlier question labels remain stable.
			question = next(q for q in reversed(questions) if q["difficulty"] == surplus)
			question["difficulty"] = target
			question["needs_teacher_review"] = True
			counts[surplus] -= 1
			counts[target] += 1


def _question_output_issue(rows, question_types, type_counts):
	"""Return a repair hint when the model omits types, misses counts, or includes answers."""
	actual = {name: 0 for name in question_types}
	invalid_type_rows = []
	answer_rows = []
	for index, row in enumerate(rows, start=1):
		if not isinstance(row, dict):
			invalid_type_rows.append(index)
			continue
		try:
			qtype = _normalize_question_type(row.get("question_type"))
		except ProviderError:
			invalid_type_rows.append(index)
		else:
			if qtype not in actual:
				invalid_type_rows.append(index)
			else:
				actual[qtype] += 1
		if re.search(r"\banswer\s*:", str(row.get("question_text") or ""), re.IGNORECASE):
			answer_rows.append(index)
	issues = []
	if invalid_type_rows or actual != type_counts:
		issues.append(
			f"Every question must have one selected question_type and counts must be exactly {json.dumps(type_counts)}."
		)
	if answer_rows:
		issues.append("Do not include answers or answer keys in question_text.")
	return " ".join(issues) if issues else None


def _html_to_pdf(html):
	"""Render paginated HTML to PDF with PyMuPDF Story, without a browser process."""
	try:
		try:
			import pymupdf
		except ImportError:  # PyMuPDF before the pymupdf import name was introduced.
			import fitz as pymupdf
	except ImportError as exc:
		raise ProviderError("PyMuPDF is required to generate model question paper PDFs.") from exc

	page_rect = pymupdf.paper_rect("a4")
	content_rect = pymupdf.Rect(48, 51, page_rect.width - 48, page_rect.height - 51)
	output = io.BytesIO()
	writer = pymupdf.DocumentWriter(output)
	try:
		story = pymupdf.Story(html=html)
		more = True
		page_count = 0
		while more:
			device = writer.begin_page(page_rect)
			more, _filled = story.place(content_rect)
			story.draw(device)
			writer.end_page()
			page_count += 1
			if page_count > 500:
				raise ProviderError("The generated paper is too long to paginate safely.")
	finally:
		writer.close()
	pdf_data = output.getvalue()
	if not pdf_data.startswith(b"%PDF-"):
		raise ProviderError("PyMuPDF did not return a valid PDF document.")
	return pdf_data


def _question_answer_space(q):
	"""Provide handwriting room proportional to question type and marks."""
	kind = str(q.get("question_type") or "").strip().casefold()
	marks = max(1, cint(math.ceil(flt(q.get("maximum_marks")))))
	if "multiple choice" in kind or kind == "mcq" or "fill" in kind:
		line_count = 2
	elif "numerical" in kind or "application" in kind:
		line_count = max(6, min(24, marks * 2))
	elif "long" in kind or "essay" in kind:
		line_count = max(7, min(28, math.ceil(marks * 2.2)))
	elif "short" in kind:
		line_count = max(3, min(14, math.ceil(marks * 1.7 + 1)))
	else:
		line_count = max(3, min(20, marks * 2))
	lines = "".join('<div class="answer-line"></div>' for _ in range(line_count))
	question_text = str(q.get("question_text") or "")
	needs_diagram = bool(q.get("diagram")) or bool(re.search(r"\b(draw|sketch|illustrate|diagram|label|plot)\b", question_text, re.IGNORECASE))
	drawing_space = '<div class="drawing-space"><small>Diagram / working space</small></div>' if needs_diagram else ""
	return f'<div class="answer-space">{drawing_space}{lines}</div>'


def _model_paper_pdf(paper, questions):
	question_html = []
	for q in questions:
		diagram = q.get("diagram") or ""
		diagram_html = f'<pre class="diagram">{escape(str(diagram))}</pre>' if diagram else ""
		difficulty = escape(str(q.get("difficulty") or "Medium"))
		answer_space = _question_answer_space(q)
		question_html.append(
			f'<div class="question"><p class="question-text"><b>{escape(str(q["question_number"]))}.</b> '
			f'{escape(str(q["question_text"]))} <span class="marks">[{flt(q["maximum_marks"]):g} marks]</span> '
			f'<span class="difficulty difficulty-{difficulty.casefold()}">{difficulty}</span></p>'
			f'{diagram_html}{answer_space}</div>'
		)
	question_html = "".join(question_html)
	html = f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
body {{ margin: 0; font-family: Arial, sans-serif; color: #202124; font-size: 11pt; line-height: 1.5; }}
h1 {{ margin: 0 0 5px; text-align: center; font-size: 19pt; }}
.subtitle {{ text-align: center; color: #555; margin-bottom: 18px; }}
.meta {{ border: 1px solid #aaa; padding: 10px 12px; margin-bottom: 16px; }}
.candidate {{ margin-top: 12px; }}
.instructions {{ margin: 14px 0 18px; }}
.question {{ margin: 0 0 17px; }}
.question-text {{ margin: 0; }}
.diagram {{ margin: 8px 0 0; padding: 8px; border: 1px solid #aaa; background: #fafafa; font: 8pt monospace; white-space: pre-wrap; }}
.marks {{ white-space: nowrap; font-size: 10pt; }}
.difficulty {{ display: inline-block; margin-left: 5px; padding: 1px 5px; border: 1px solid #888; border-radius: 8px; font-size: 8pt; }}
.difficulty-easy {{ color: #176b35; }} .difficulty-medium {{ color: #8a5a00; }} .difficulty-hard {{ color: #a52a2a; }}
.answer-space {{ margin: 7px 0 0 16px; }}
.answer-line {{ height: 18pt; border-bottom: 0.6px solid #c7c7c7; }}
.drawing-space {{ position: relative; height: 92pt; margin: 7px 0; border: 0.7px solid #aaa; }}
.drawing-space small {{ position: absolute; top: 3px; right: 5px; color: #888; font-size: 7pt; }}
</style></head><body>
<h1>{escape(str(paper.paper_title or 'Employee Assessment'))}</h1>
<div class="subtitle">Employee Assessment Question Paper</div>
<div class="meta"><b>Employee Group:</b> {escape(str(paper.employee_group or '—'))}<br>
<b>Assessment Plan:</b> {escape(str(paper.assessment_plan or '—'))}<br>
<b>Duration:</b> {cint(paper.duration_minutes)} minutes &nbsp;&nbsp; <b>Maximum Marks:</b> {flt(paper.total_marks):g}
<div class="candidate"><b>Employee Name:</b> __________________________ &nbsp; <b>Employee ID:</b> ______________</div>
<div><b>Date:</b> __________________ &nbsp; <b>Signature:</b> __________________________</div></div>
<div class="instructions"><b>Instructions:</b> Answer all questions. Write your answers clearly. Marks for each question are shown beside it.</div>
{question_html}
</body></html>"""
	return _html_to_pdf(html)


def _model_answer_pdf(paper, questions, answers):
	answers_by_number = {str(answer["question_number"]): answer for answer in answers}
	answer_html = []
	for question in questions:
		answer = answers_by_number[str(question["question_number"])]
		points = answer.get("marking_points") or []
		points_html = "".join(f"<li>{escape(str(point))}</li>" for point in points)
		diagram = answer.get("diagram") or question.get("diagram") or ""
		diagram_html = f'<pre class="diagram">{escape(str(diagram))}</pre>' if diagram else ""
		question_diagram = question.get("diagram") or ""
		question_diagram_html = f'<pre class="diagram">{escape(str(question_diagram))}</pre>' if question_diagram else ""
		answer_html.append(
			f'<div class="answer"><h2>Question {escape(str(question["question_number"]))} '
			f'[{escape(str(question["question_type"]))}] · {flt(question["maximum_marks"]):g} marks</h2>'
			f'<p class="question-text">{escape(str(question["question_text"]))}</p>'
			f'{question_diagram_html}'
			f'<p class="model-answer"><b>Model answer:</b> {escape(str(answer["model_answer"]))}</p>'
			f'{f"<ul>{points_html}</ul>" if points_html else ""}{diagram_html}</div>'
		)
	html = f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
body {{ margin: 0; font-family: Arial, sans-serif; color: #202124; font-size: 10.5pt; line-height: 1.5; }}
h1 {{ margin: 0 0 5px; text-align: center; font-size: 19pt; }}
h2 {{ margin: 0 0 7px; font-size: 12pt; color: #31214f; }}
.subtitle {{ text-align: center; color: #555; margin-bottom: 18px; }}
.meta {{ border: 1px solid #aaa; padding: 10px 12px; margin-bottom: 16px; }}
.answer {{ margin: 0 0 18px; padding: 0 0 12px; border-bottom: 1px solid #ddd; }}
.question-text {{ color: #555; }}
.model-answer {{ white-space: pre-wrap; }}
.diagram {{ margin: 8px 0; padding: 8px; border: 1px solid #aaa; background: #fafafa; font: 8pt monospace; white-space: pre-wrap; }}
ul {{ margin: 5px 0 0; padding-left: 22px; }}
</style></head><body>
<h1>{escape(str(paper.paper_title or 'Employee Assessment'))}</h1>
<div class="subtitle">Model Answer Key · For evaluator use</div>
<div class="meta"><b>Employee Group:</b> {escape(str(paper.employee_group or '—'))}<br>
<b>Assessment Plan:</b> {escape(str(paper.assessment_plan or '—'))}<br>
<b>Duration:</b> {cint(paper.duration_minutes)} minutes &nbsp;&nbsp; <b>Maximum Marks:</b> {flt(paper.total_marks):g}</div>
{"".join(answer_html)}
</body></html>"""
	return _html_to_pdf(html)


def _model_answer_batches(questions):
	"""Group answers by type and keep each response small enough for configured output limits."""
	batch_sizes = {
		"MCQ": 12,
		"Multiple choice": 12,
		"Fill in the blanks": 12,
		"Short answer": 12,
		"Long answer": 5,
		"Numerical": 8,
	}
	grouped = {}
	for question in questions:
		grouped.setdefault(question["question_type"], []).append(question)
	for question_type, rows in grouped.items():
		batch_size = batch_sizes.get(question_type, 6)
		for index in range(0, len(rows), batch_size):
			yield question_type, rows[index : index + batch_size]


def _response_array(response, key):
	"""Read the requested array, including models that wrap it in a schema-like object."""
	if isinstance(response, list):
		return response
	if not isinstance(response, dict):
		return None
	rows = response.get(key)
	if isinstance(rows, list):
		return rows
	properties = response.get("properties")
	if isinstance(properties, dict) and isinstance(properties.get(key), list):
		return properties[key]
	return None


def _should_split_generation_batch(error):
	message = str(error).casefold()
	return "output-token limit" in message or "returned invalid json" in message


def _model_answer_guidance(question_type, marks):
	"""Give answer depth and structure appropriate to the selected assessment type."""
	kind = str(question_type or "").casefold()
	marks = max(1, cint(marks))
	if kind in {"mcq", "multiple choice"}:
		return f"Give the correct option or answer and explain the rationale for {marks} marks using the syllabus."
	if kind == "short answer":
		return (
			f"Give a complete explanation appropriate for {marks} marks: answer directly, define the key idea, "
			"explain its important points, and add a relevant example when supported. Include concise marking_points. "
			"Avoid one-line answers."
		)
	if kind == "long answer":
		return (
			f"Write a developed answer appropriate for {marks} marks, with a short introduction, organized explanation of the main concepts or steps, "
			"a relevant example or application, and a brief conclusion. Use clear line breaks or short headings where helpful. "
			"Include concise marking_points covering the key scoring elements."
		)
	if kind.startswith("numerical"):
		return (
			"Show a worked solution: identify the given values, state the formula or principle, substitute values, "
			"show each calculation step, then state the final result with units and a brief check. "
			"Never invent missing values. If the question is an application without numbers, show the reasoning steps and result. "
			"Put the essential formula and calculation steps in marking_points."
		)
	if kind == "fill in the blanks":
		return "Give the exact word or phrase that completes the blank, followed by one brief explanatory sentence."
	return "Answer fully and clearly at a depth appropriate to the marks, and include the key scoring points."


def process_model_paper_record(paper_name, processing_job_id=None, configuration=None):
	paper = frappe.get_doc("Drheal Model Question Paper", paper_name)
	if processing_job_id and paper.generation_job_id != processing_job_id:
		return {"status": "superseded", "paper": paper_name}
	frappe.db.set_value(paper.doctype, paper.name, {"status": "Processing", "error": None}, update_modified=False)
	frappe.db.commit()
	try:
		configuration = configuration or {}
		stored_distribution = json.loads(paper.question_types or "{}")
		syllabus_files = configuration.get("syllabus_files") or stored_distribution.get("syllabus_files") or [paper.source_syllabus]
		syllabus_contexts = []
		visual_parts = []
		for index, file_url in enumerate(syllabus_files, start=1):
			syllabus_text = _syllabus_text(file_url)
			syllabus_contexts.append(f"SOURCE {index}: {file_url}\n" + _syllabus_generation_context(file_url, syllabus_text))
			visual_parts.extend(_syllabus_visual_parts(file_url))
		syllabus_context = "\n\n".join(syllabus_contexts)
		type_counts = configuration.get("question_type_counts") or stored_distribution.get("counts", stored_distribution)
		type_marks = configuration.get("question_type_marks") or stored_distribution.get("marks_each", {})
		if isinstance(type_counts, list):
			base, remainder = divmod(cint(paper.question_count), len(type_counts) or 1)
			type_counts = {name: base + (index < remainder) for index, name in enumerate(type_counts)}
		percentages = configuration.get("difficulty_percentages") or json.loads(paper.difficulty_distribution or "{}")
		targets = configuration.get("difficulty_targets") or _difficulty_targets(paper.question_count, percentages)[1]
		type_sequence = [name for name, count in type_counts.items() for _ in range(cint(count))]
		question_difficulties = _normalize_question_difficulties(
			cint(paper.question_count), configuration.get("question_difficulties") or stored_distribution.get("question_difficulties") or {}
		)
		if question_difficulties:
			automatic_targets = _difficulty_targets(cint(paper.question_count) - len(question_difficulties), percentages)[1]
			automatic_sequence = [name for name in DIFFICULTIES for _ in range(cint(automatic_targets.get(name)))]
			random.Random(f"{paper.name}:{paper.paper_number}:auto-difficulty").shuffle(automatic_sequence)
			automatic_iter = iter(automatic_sequence)
			difficulty_sequence = [question_difficulties.get(str(index + 1)) or next(automatic_iter) for index in range(cint(paper.question_count))]
		else:
			difficulty_sequence = [name for name in DIFFICULTIES for _ in range(cint(targets.get(name)))]
			random.Random(f"{paper.name}:{paper.paper_number}").shuffle(difficulty_sequence)
		if len(type_sequence) != cint(paper.question_count) or len(difficulty_sequence) != cint(paper.question_count):
			raise ProviderError("The question-type or difficulty distribution does not match the configured question count.")
		random.Random(f"{paper.name}:{paper.paper_number}").shuffle(difficulty_sequence)
		question_slots = [
			{
				"question_number": str(index + 1),
				"question_type": type_sequence[index],
				"maximum_marks": round(flt(type_marks.get(type_sequence[index])), 2),
				"difficulty": difficulty_sequence[index],
			}
			for index in range(len(type_sequence))
		]
		questions = []
		slot_index = 0
		batch_size = 10
		no_progress_attempts = 0
		visual_parts_pending = visual_parts
		while slot_index < len(question_slots):
			batch_slots = question_slots[slot_index : slot_index + batch_size]
			schedule = "\n".join(
				f"Question {slot['question_number']}: {slot['question_type']}, "
				f"{slot['maximum_marks']:g} marks, {slot['difficulty']} difficulty."
				for slot in batch_slots
			)
			previous_questions = [question["question_text"] for question in questions[-20:]]
			prompt = (
				f"Assessment plan: {paper.assessment_plan}\nEmployee group: {paper.employee_group}\n"
				f"Department: {paper.department or 'Not specified'}\nPaper set: {paper.paper_number}\n"
				f"Total marks: {flt(paper.total_marks):g}\nDuration: {paper.duration_minutes} minutes\n\n"
				f"Generate exactly {len(batch_slots)} new questions for these slots, in the listed order:\n{schedule}\n\n"
				f"Questions already written for this paper; do not repeat them: {json.dumps(previous_questions, ensure_ascii=False)}\n\n"
				"Use only the syllabus excerpts and any visual references attached to this request. Match each slot's question type and difficulty. "
				"Write clear questions with enough context for the marks. Numerical questions must include all values needed to solve them. "
				"For questions that need a diagram, add a simple readable ASCII diagram in diagram; otherwise use an empty diagram value. "
				"Do not include answers. Return only this JSON shape, with one object per requested slot: "
				"{\"questions\":[{\"question_text\":\"...\",\"diagram\":\"...\"}]}\n\n"
				"SYLLABUS EXCERPTS\n" + syllabus_context
			)
			parts = visual_parts_pending
			visual_parts_pending = None
			try:
				response = generate_json(
					prompt,
					"Return only a JSON object with a questions array. Use one question object per requested slot. Do not return a JSON schema, type, or properties wrapper.",
					None,
					parts=parts,
					reasoning_effort="none",
				)
			except ProviderError as exc:
				if _should_split_generation_batch(exc) and batch_size > 1:
					batch_size = max(1, batch_size // 2)
					visual_parts_pending = None
					continue
				raise
			rows = _response_array(response, "questions")
			accepted = 0
			for row in (rows or [])[: len(batch_slots)]:
				if not isinstance(row, dict):
					break
				text = normalize_text(row.get("question_text") or "")
				if not text:
					break
				slot = question_slots[slot_index]
				questions.append({
					"question_number": slot["question_number"],
					"question_type": slot["question_type"],
					"question_text": text,
					"maximum_marks": slot["maximum_marks"],
					"difficulty": slot["difficulty"],
					"needs_teacher_review": False,
					"diagram": normalize_text(row.get("diagram") or ""),
				})
				slot_index += 1
				accepted += 1
			if accepted:
				no_progress_attempts = 0
			else:
				no_progress_attempts += 1
				if no_progress_attempts >= 2:
					raise ProviderError(f"The AI did not return a usable question for question {question_slots[slot_index]['question_number']}.")
		marks_total = round(sum(row["maximum_marks"] for row in questions), 2)
		if abs(marks_total - round(flt(paper.total_marks), 2)) > 0.01:
			raise ProviderError(f"Question marks total {marks_total:g}; expected {flt(paper.total_marks):g}. Retry generation.")
		answers_by_number = {}
		pending_answer_batches = list(_model_answer_batches(questions))
		while pending_answer_batches:
			question_type, answer_batch = pending_answer_batches.pop(0)
			batch_numbers = {str(question["question_number"]) for question in answer_batch}
			marks_each = answer_batch[0]["maximum_marks"]
			answer_prompt = (
				f"Create model answers for this {question_type} section of the employee assessment. Use only the supplied syllabus.\n"
				f"Paper: {paper.paper_title}\nQuestion type: {question_type}\nMarks each: {marks_each:g}\n"
				f"Questions: {json.dumps(answer_batch, ensure_ascii=False)}\n\n"
				f"{_model_answer_guidance(question_type, marks_each)}\n"
				"Return exactly one answer for every supplied question, preserving question_number. "
				"For answers that need a diagram, include a clear ASCII diagram of at most 8 lines; otherwise omit diagram. "
				"Use a diagram from the question when relevant. Do not omit, add, or renumber questions, and do not invent facts. "
				"Keep each answer focused on its own question.\n\nSYLLABUS EXCERPTS\n" + syllabus_context
			)
			try:
				answer_response = generate_json(
					answer_prompt,
					"You write accurate, useful educator model answers using only the supplied syllabus. Follow the requested depth and worked steps. Return strict JSON.",
					MODEL_ANSWER_SCHEMA,
					reasoning_effort="none",
				)
			except ProviderError as exc:
				if _should_split_generation_batch(exc) and len(answer_batch) > 1:
					midpoint = len(answer_batch) // 2
					pending_answer_batches[0:0] = [
						(question_type, answer_batch[:midpoint]),
						(question_type, answer_batch[midpoint:]),
					]
					continue
				raise
			answer_rows = _response_array(answer_response, "answers")
			if not isinstance(answer_rows, list) or len(answer_rows) != len(answer_batch):
				if len(answer_batch) > 1:
					midpoint = len(answer_batch) // 2
					pending_answer_batches[0:0] = [
						(question_type, answer_batch[:midpoint]),
						(question_type, answer_batch[midpoint:]),
					]
					continue
				raise ProviderError(f"The AI did not return a model answer for the {question_type} question.")
			seen_batch, batch_answers = set(), {}
			invalid_batch = False
			for answer in answer_rows:
				if not isinstance(answer, dict):
					invalid_batch = True
					break
				number = str(answer.get("question_number") or "").strip()
				model_answer = normalize_text(answer.get("model_answer") or "")
				if number not in batch_numbers or number in seen_batch or not model_answer:
					invalid_batch = True
					break
				seen_batch.add(number)
				points = answer.get("marking_points") or []
				if not isinstance(points, list):
					points = []
				batch_answers[number] = {
					"question_number": number,
					"model_answer": model_answer,
					"marking_points": [normalize_text(point) for point in points if normalize_text(point)],
					"diagram": normalize_text(answer.get("diagram") or ""),
				}
			if invalid_batch or seen_batch != batch_numbers:
				if len(answer_batch) > 1:
					midpoint = len(answer_batch) // 2
					pending_answer_batches[0:0] = [
						(question_type, answer_batch[:midpoint]),
						(question_type, answer_batch[midpoint:]),
					]
					continue
				raise ProviderError(f"The {question_type} model answer is missing, duplicated, or blank.")
			answers_by_number.update(batch_answers)
		if set(answers_by_number) != {str(question["question_number"]) for question in questions}:
			raise ProviderError("The model answer key does not cover every question.")
		answers = [answers_by_number[str(question["question_number"])] for question in questions]
		file_content = _model_paper_pdf(paper, questions)
		attached = save_file(
			f"{paper.name}-model-question-paper.pdf", file_content,
			paper.doctype, paper.name, is_private=1,
		)
		answer_file_content = _model_answer_pdf(paper, questions, answers)
		answer_attached = save_file(
			f"{paper.name}-model-answer-key.pdf", answer_file_content,
			paper.doctype, paper.name, is_private=1,
		)
		frappe.db.set_value(paper.doctype, paper.name, {
			"status": "Completed", "generated_file": attached.file_url,
			"answer_file": answer_attached.file_url,
			"questions": json.dumps(questions, ensure_ascii=False), "error": None,
			"generation_job_id": None,
		}, update_modified=False)
		return {"status": "completed", "paper": paper_name, "file_url": attached.file_url}
	except Exception as exc:
		if not frappe.flags.in_test:
			frappe.db.rollback()
		message = f"{type(exc).__name__}: {str(exc)[:1500]}"
		frappe.db.set_value(paper.doctype, paper.name, {
			"status": "Failed", "error": message, "generation_job_id": None,
		}, update_modified=False)
		if not frappe.flags.in_test:
			frappe.db.commit()
		frappe.logger("drheal_ai_exam_evaluation").error({
			"event": "model_question_paper_generation_failed", "paper": paper_name, "error": message,
		})
		raise


def use_model_paper_for_plan(paper_name):
	_require_generator_role()
	paper = check_doc(frappe.get_doc("Drheal Model Question Paper", paper_name), "read")
	if paper.status != "Completed" or not paper.generated_file:
		frappe.throw("Only a completed generated paper can be used for an Assessment Plan.")
	plan = check_doc(frappe.get_doc("Drheal Assessment Plan", paper.assessment_plan), "write")
	file_doc = get_file_document(paper.generated_file)
	file_data = file_doc.get_content()
	if isinstance(file_data, str):
		file_data = file_data.encode("utf-8")
	try:
		questions = json.loads(paper.questions or "[]")
	except (TypeError, ValueError) as exc:
		raise ProviderError("The generated question data is invalid.") from exc
	if not isinstance(questions, list) or not questions:
		frappe.throw("The generated paper contains no questions.")
	plan_file = file_doc
	if file_doc.attached_to_doctype != plan.doctype or file_doc.attached_to_name != plan.name:
		plan_file = save_file(file_doc.file_name, file_data, plan.doctype, plan.name, is_private=1)
	frappe.db.set_value(plan.doctype, plan.name, {
		"custom_question_paper": plan_file.file_url,
		"custom_generated_model_paper": paper.generated_file,
		"custom_question_data": json.dumps({"questions": questions, "warnings": []}, ensure_ascii=False),
		"custom_question_count": len(questions),
		"custom_question_paper_hash": content_hash(file_data),
		"custom_question_paper_status": "Extracted",
		"custom_question_paper_error": None,
		"custom_question_paper_job_id": None,
	}, update_modified=False)
	return {"status": "applied", "assessment_plan": plan.name, "assessment_name": plan.assessment_name, "employee_group": plan.employee_group, "paper": paper.name, "paper_title": paper.paper_title}


def get_model_paper(paper_name):
	require_user()
	paper = check_doc(frappe.get_doc("Drheal Model Question Paper", paper_name), "read")
	try:
		questions = json.loads(paper.questions or "[]")
	except (TypeError, ValueError):
		questions = []
	return {
		"name": paper.name, "paper_title": paper.paper_title,
		"assessment_plan": paper.assessment_plan, "employee_group": paper.employee_group,
		"status": paper.status, "total_marks": paper.total_marks,
		"duration_minutes": paper.duration_minutes, "question_count": paper.question_count,
		"generated_file": paper.generated_file, "answer_file": paper.answer_file, "error": paper.error,
		"questions": questions,
	}


def _syllabus_topic_outline(pages, max_chars=10000, max_pages=24):
	"""Build a compact page-spread outline so topic extraction fits small provider prompt limits."""
	pages = pages or []
	if not pages:
		return ""
	stride = max(1, math.ceil(len(pages) / max_pages))
	selected_pages = pages[::stride][:max_pages]
	if pages[-1] not in selected_pages and len(selected_pages) < max_pages:
		selected_pages.append(pages[-1])
	per_page = max(200, max_chars // max(1, len(selected_pages)))
	heading_pattern = re.compile(
		r"^(?:chapter|unit|module|part|section|lesson|topic|appendix)\b|^\d+(?:\.\d+)*[.)]?\s+|^[IVXLC]+[.)]\s+",
		re.IGNORECASE,
	)
	outline = []
	for page in selected_pages:
		lines = [line.strip() for line in normalize_text(page.get("text") or "").splitlines() if line.strip()]
		headings = [
			line for line in lines
			if len(line) <= 160 and (
				heading_pattern.search(line)
				or (line.isupper() and len(line) >= 4)
				or (line.istitle() and not line.endswith((".", ";", ",")))
			)
		]
		content = "\n".join(dict.fromkeys(headings[:10] or lines[:4]))[:per_page]
		if content:
			outline.append(f"[Page {page.get('page_number', '')}]\n{content}")
	return "\n\n".join(outline)[:max_chars]


def extract_syllabus_topics(syllabus_file):
	"""Read syllabus headings for the generator preview without sending the full document."""
	_require_generator_role()
	if not syllabus_file:
		frappe.throw("Upload a syllabus file first.")
	get_file_document(syllabus_file)
	text = _syllabus_text(syllabus_file)
	extracted = extract_document_text(file_url=syllabus_file, use_ocr=False)
	outline = _syllabus_topic_outline(extracted.get("pages")) or text[:10000]
	schema = {
		"type": "OBJECT",
		"properties": {"topics": {"type": "ARRAY", "items": {
			"type": "OBJECT", "properties": {
				"chapter": {"type": "STRING"}, "summary": {"type": "STRING"},
			}, "required": ["chapter", "summary"],
		}}},
		"required": ["topics"],
	}
	response = generate_json(
		"Identify the main chapters or distinct topics explicitly covered in this syllabus. "
		"Return at most 12 items in the document's order. Do not add topics that are not present. "
		"For each item return a short summary. The input is a compact page-spread outline, so prioritize explicit headings and chapter names.\n\nSYLLABUS OUTLINE\n" + outline,
		"You extract a syllabus table of contents faithfully. Return strict JSON and do not use outside knowledge.",
		schema,
	)
	rows = response.get("topics") if isinstance(response, dict) else None
	if not isinstance(rows, list):
		raise ProviderError("The AI provider did not return a syllabus topic list.")
	topics, seen = [], set()
	for row in rows[:12]:
		if not isinstance(row, dict):
			continue
		chapter = normalize_text(row.get("chapter") or "")
		if chapter and chapter.casefold() not in seen:
			topics.append({"chapter": chapter[:160], "summary": normalize_text(row.get("summary") or "")[:400]})
			seen.add(chapter.casefold())
	return {"topics": topics}
