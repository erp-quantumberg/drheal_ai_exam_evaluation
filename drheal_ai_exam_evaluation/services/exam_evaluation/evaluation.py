"""Answer-sheet OCR, anonymous AI evaluation and teacher-controlled results."""

import hashlib
import io
import json
import mimetypes
import os
import re
import uuid

import frappe
from frappe.utils import now
from pypdf import PdfReader

from .documents import content_hash, normalize_text, read_upload, redact_header, validate_upload
from .gemini import GeminiError, generate_content, generate_json, inline_part
from .permissions import require_reviewer, require_teacher
from .settings import get_generation_model

OCR_ANSWER_PROMPT = (
	"Transcribe handwritten and printed answers in reading order, preserving question numbers. "
	"Ignore and do not repeat any employee name, roll number, or identifying header. "
	"Do not solve the questions. Return only the transcribed answers."
)

EXTRACTION_SCHEMA = {
	"type": "OBJECT",
	"properties": {
		"answers": {
			"type": "ARRAY",
			"items": {
				"type": "OBJECT",
				"properties": {
					"question_number": {"type": "NUMBER"},
					"employee_answer": {"type": "STRING"},
					"ocr_confidence": {"type": "NUMBER"},
					"unclear_handwriting": {"type": "BOOLEAN"},
				},
				"required": ["question_number", "employee_answer"],
			},
		}
	},
	"required": ["answers"],
}

EVALUATION_SCHEMA = {
	"type": "OBJECT",
	"properties": {
		"awarded_marks": {"type": "NUMBER"},
		"feedback": {"type": "STRING"},
		"evaluation_reason": {"type": "STRING"},
		"confidence": {"type": "NUMBER"},
	},
	"required": ["awarded_marks", "feedback", "evaluation_reason", "confidence"],
}


def anonymous_id(sheet):
	"""Stable pseudonym; employee names and roll numbers are never sent to Gemini."""

	source = "|".join(
		[str(part) for part in (getattr(frappe.local, "site", "site"), sheet.question_paper, sheet.name, sheet.employee_roll_number)]
	)
	return "ANON-" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:12].upper()


def sanitize_employee_text(text, sheet):
	"""Remove personal identifiers before any text is sent to the AI provider."""

	if not text:
		return ""
	result = str(text)
	result = re.sub(r"(?im)^\s*(employee\s*)?(name|roll\s*(no|number)?|register\s*(no|number)?)\s*[:.-].*$", "[HEADING REMOVED]", result)
	for value in (sheet.employee_name, sheet.employee_roll_number):
		if value:
			result = re.sub(re.escape(str(value)), "[ANONYMOUS]", result, flags=re.IGNORECASE)
	result = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[CONTACT REMOVED]", result)
	result = re.sub(r"\b(?:\+?\d[\d -]{7,}\d)\b", "[CONTACT REMOVED]", result)
	return normalize_text(result)


def compute_totals(evaluation):
	maximum = sum(float(item.maximum_marks or 0) for item in evaluation.items)
	obtained = sum(float(item.final_marks or 0) for item in evaluation.items)
	evaluation.total_marks = maximum
	evaluation.obtained_marks = round(obtained, 2)
	evaluation.percentage = round((obtained / maximum * 100) if maximum else 0, 2)
	return evaluation


def _read_answer_file(data, file_name):
	"""Extract page text; OCR only redacted page images (no identifying header)."""

	extension = os.path.splitext((file_name or "").lower())[1]
	pages = []
	if extension == ".pdf":
		reader = PdfReader(io.BytesIO(data))
		for index, page in enumerate(reader.pages, start=1):
			try:
				text = page.extract_text() or ""
			except Exception as exc:
				frappe.logger("drheal_ai_exam_evaluation_education").warning(
					{"event": "answer_pdf_extraction_failed", "page": index, "error": str(exc)[:300]}
				)
				text = ""
			text = normalize_text(text)
			if len(text.strip()) < 30:
				ocr_texts = []
				for image in page.images:
					image_mime = mimetypes.guess_type(image.name or "")[0] or "image/png"
					redacted, redacted_mime = redact_header(image.data, image_mime, fraction=0.06)
					ocr_texts.append(
						generate_content(OCR_ANSWER_PROMPT, inline_part(redacted, redacted_mime))
					)
				if not ocr_texts:
					raise GeminiError(
						f"Page {index} appears scanned but has no embedded image. "
						"Please upload the answer sheet as PNG/JPEG images."
					)
				text = normalize_text("\n".join(ocr_texts))
			pages.append({"page_number": index, "text": text})
	elif extension in (".png", ".jpg", ".jpeg", ".webp"):
		mime_type = mimetypes.guess_type(file_name)[0] or "image/png"
		redacted, redacted_mime = redact_header(data, mime_type, fraction=0.06)
		pages.append(
			{
				"page_number": 1,
				"text": normalize_text(
					generate_content(OCR_ANSWER_PROMPT, inline_part(redacted, redacted_mime))
				),
			}
		)
	else:
		pages.append({"page_number": 1, "text": normalize_text(data.decode("utf-8", errors="replace"))})
	return pages


def _parse_answers(sheet, paper, raw_text):
	questions = [
		f"{item.question_number}. {item.question_text}" for item in paper.generated_questions
	]
	response = generate_json(
		"Anonymous submission " + anonymous_id(sheet) + "\n\n"
		"Questions:\n" + "\n".join(questions) + "\n\n"
		"Employee answers (already de-identified):\n" + raw_text + "\n\n"
		"Match each answer to a question number. Return JSON with an 'answers' array. "
		"ocr_confidence is 0..1. Set unclear_handwriting to true when any answer is illegible.",
		system_instruction=(
			"You extract employee answers for grading. Never include or infer employee names "
			"or roll numbers. Do not grade. Return strict JSON only."
		),
		response_schema=EXTRACTION_SCHEMA,
	)
	answers = response.get("answers") if isinstance(response, dict) else response
	if not isinstance(answers, list):
		raise GeminiError("Gemini did not return an answers array.")

	valid_numbers = {int(item.question_number) for item in paper.generated_questions}
	result = []
	for item in answers:
		if not isinstance(item, dict):
			continue
		try:
			number = int(item.get("question_number"))
		except (TypeError, ValueError):
			continue
		if number not in valid_numbers:
			continue
		try:
			confidence = float(item.get("ocr_confidence", 0.8))
		except (TypeError, ValueError):
			confidence = 0.8
		result.append(
			{
				"question_number": number,
				"employee_answer": sanitize_employee_text(item.get("employee_answer", ""), sheet),
				"ocr_confidence": max(0.0, min(1.0, confidence)),
				"unclear_handwriting": bool(item.get("unclear_handwriting")),
			}
		)
	return result


def _set_sheet_status(sheet_name, status, **values):
	values["processing_status"] = status
	frappe.db.set_value("AI Education Answer Sheet", sheet_name, values, update_modified=False)


def extract_answer_sheet(sheet_name):
	"""OCR/extract and save question-wise answers without any personal identifiers."""

	sheet = frappe.get_doc("AI Education Answer Sheet", sheet_name)
	sheet.check_permission("write")
	paper = frappe.get_doc("AI Education Question Paper", sheet.question_paper)
	if not paper.generated_questions:
		frappe.throw("The selected question paper has no questions to evaluate against.")

	data, file_name, _mime = read_upload(file_url=sheet.answer_sheet_file)
	validate_upload(file_name, data)
	pages = _read_answer_file(data, file_name)
	combined = "\n\n".join(
		f"[Page {item['page_number']}]\n{item['text']}" for item in pages if item["text"]
	)
	sanitized = sanitize_employee_text(combined, sheet)
	if not sanitized:
		raise GeminiError("No answers could be extracted from the uploaded answer sheet.")

	answers = _parse_answers(sheet, paper, sanitized)
	if not answers:
		raise GeminiError("No answers could be matched to the question paper.")

	sheet.reload()
	sheet.extracted_answer_text = sanitized
	sheet.parsed_answers_json = json.dumps(answers)
	sheet.content_hash = content_hash(data)
	sheet.source_file_name = file_name
	sheet.anonymous_id = anonymous_id(sheet)
	sheet.save(ignore_permissions=True)
	return {"sheet": sheet_name, "answers": len(answers), "anonymous_id": sheet.anonymous_id}


def evaluate_answer_sheet(sheet_name, force=False):
	"""Evaluate each answer using model answers and rubrics, then create a pending review."""

	sheet = frappe.get_doc("AI Education Answer Sheet", sheet_name)
	existing = frappe.db.get_value("AI Education Evaluation", {"answer_sheet": sheet_name}, "name")
	if existing and not force:
		return {"status": "already_evaluated", "evaluation": existing}

	if not sheet.extracted_answer_text or not sheet.parsed_answers_json:
		extract_answer_sheet(sheet_name)
		sheet.reload()

	paper = frappe.get_doc("AI Education Question Paper", sheet.question_paper)
	answers = {
		int(item["question_number"]): item
		for item in json.loads(sheet.parsed_answers_json or "[]")
	}
	evaluation = frappe.get_doc(
		{
			"doctype": "AI Education Evaluation",
			"answer_sheet": sheet_name,
			"question_paper": paper.name,
			"evaluation_status": "Pending Review",
		}
	)

	for question in paper.generated_questions:
		answer = answers.get(int(question.question_number), {})
		employee_answer = answer.get("employee_answer") or "No answer provided."
		maximum = float(question.marks or 0)
		try:
			result = generate_json(
				"Anonymous submission " + anonymous_id(sheet) + "\n"
				f"Question {question.question_number}: {question.question_text}\n"
				f"Maximum marks: {maximum}\n"
				f"Model answer: {question.model_answer}\n"
				f"Marking rubric: {question.marking_rubric}\n"
				f"Employee answer: {employee_answer}\n\n"
				"Award partial marks wherever justified by the rubric. Accept semantically "
				"correct answers even with different wording. Do not penalise spelling unless "
				"the spelling changes the meaning. Never award more than the maximum marks. "
				"confidence is 0..1 and should be low when the answer is unclear. Return strict JSON.",
				system_instruction=(
					"You are a fair school examiner. Grade only the supplied anonymised answer. "
					"Never mention or infer employee identity. Return strict JSON only."
				),
				response_schema=EVALUATION_SCHEMA,
			)
		except GeminiError as exc:
			# A single failed question must not silently become zero marks.
			result = {
				"awarded_marks": 0,
				"feedback": "AI evaluation failed; teacher review required.",
				"evaluation_reason": str(exc)[:500],
				"confidence": 0,
			}

		try:
			awarded = max(0.0, min(maximum, float(result.get("awarded_marks", 0))))
			confidence = max(0.0, min(1.0, float(result.get("confidence", 0))))
		except (TypeError, ValueError):
			awarded = 0.0
			confidence = 0.0

		flags = []
		ocr_confidence = float(answer.get("ocr_confidence", 0.8))
		if answer.get("unclear_handwriting"):
			flags.append("unclear_handwriting")
		if ocr_confidence < 0.6:
			flags.append("low_confidence_ocr")
		if confidence < 0.6:
			flags.append("low_confidence_ai")
		if flags:
			flags.append("requires_teacher_confirmation")

		evaluation.append(
			"items",
			{
				"question": question.name,
				"question_number": question.question_number,
				"employee_answer": employee_answer,
				"model_answer": question.model_answer,
				"maximum_marks": maximum,
				"awarded_marks": round(awarded, 2),
				"ai_feedback": str(result.get("feedback") or "")[:5000],
				"evaluation_reason": str(result.get("evaluation_reason") or "")[:5000],
				"confidence": round(confidence, 4),
				"ocr_confidence": round(ocr_confidence, 4),
				"flags": ", ".join(flags),
				"teacher_override": 0,
				"final_marks": round(awarded, 2),
				"teacher_confirmed": 0 if flags else 1,
			},
		)

	compute_totals(evaluation)
	evaluation.insert(ignore_permissions=True)
	frappe.db.set_value(
		"AI Education Answer Sheet",
		sheet_name,
		{"evaluation": evaluation.name, "processing_status": "Evaluated", "processing_error": None},
		update_modified=False,
	)
	return {"status": "evaluated", "evaluation": evaluation.name}


def process_answer_sheet(sheet_name):
	"""Full background workflow: extract, match, evaluate and store a pending review."""

	sheet = frappe.get_doc("AI Education Answer Sheet", sheet_name)
	if sheet.processing_status in ("Processing", "Evaluated") and not frappe.flags.in_test:
		return {"status": "skipped", "sheet": sheet_name}

	_set_sheet_status(sheet_name, "Processing", processing_error=None)
	try:
		extract_answer_sheet(sheet_name)
		result = evaluate_answer_sheet(sheet_name, force=False)
		return {"status": "evaluated", **result}
	except Exception as exc:
		if not frappe.flags.in_test:
			frappe.db.rollback()
		message = f"{type(exc).__name__}: {str(exc)[:1500]}"
		frappe.logger("drheal_ai_exam_evaluation_education").error(
			{"event": "answer_sheet_evaluation_failed", "sheet": sheet_name, "message": message}
		)
		_set_sheet_status(sheet_name, "Failed", processing_error=message)
		raise


def enqueue_answer_processing(sheet_name, retry_queued=False):
	"""Queue answer processing on the default worker and support a safe queued-job retry."""

	sheet = frappe.get_doc("AI Education Answer Sheet", sheet_name)
	sheet.check_permission("write")
	if sheet.processing_status == "Processing":
		frappe.throw("This answer sheet is already being processed.")
	if sheet.processing_status == "Evaluated":
		return {"status": "already_evaluated", "sheet": sheet_name, "evaluation": sheet.evaluation}
	if sheet.processing_status == "Queued" and not retry_queued:
		return {
			"status": "queued",
			"sheet": sheet_name,
			"job_id": sheet.processing_job_id,
			"message": "This answer sheet is already queued. Use Retry Queued Job if it has not started.",
		}

	job_id = (
		f"ai_edu_sheet_retry_{uuid.uuid4().hex}"
		if retry_queued
		else f"ai_edu_sheet_{getattr(frappe.local, 'site', 'site')}_{sheet_name}"
	)
	_set_sheet_status(
		sheet_name,
		"Queued",
		processing_error=None,
		processing_job_id=job_id,
	)
	try:
		frappe.enqueue(
			"drheal_ai_exam_evaluation.services.exam_evaluation.evaluation.process_answer_sheet",
			queue="default",
			timeout=1500,
			job_id=job_id,
			deduplicate=True,
			sheet_name=sheet_name,
		)
	except Exception as exc:
		message = f"{type(exc).__name__}: {str(exc)[:1500]}"
		_set_sheet_status(
			sheet_name,
			"Failed",
			processing_error=message,
			processing_job_id=None,
		)
		raise

	return {"status": "queued", "sheet": sheet_name, "job_id": job_id}


def apply_teacher_override(item_name, marks, reason="", confirm=False):
	"""Keep AI marks intact and record an auditable teacher adjustment."""

	require_teacher()
	item = frappe.get_doc("AI Education Evaluation Item", item_name)
	evaluation = frappe.get_doc("AI Education Evaluation", item.parent)
	evaluation.check_permission("write")

	try:
		new_marks = float(marks)
	except (TypeError, ValueError):
		frappe.throw("Marks must be a number.")
	if new_marks < 0 or new_marks > float(item.maximum_marks):
		frappe.throw("Final marks must be between zero and the maximum marks.")

	item.previous_final_marks = item.final_marks
	item.final_marks = round(new_marks, 2)
	item.teacher_override = 1
	item.override_by = frappe.session.user
	item.override_on = now()
	item.override_reason = str(reason or "")[:500]
	if confirm:
		item.teacher_confirmed = 1
		item.confirmed_by = frappe.session.user
		item.confirmed_on = now()
	item.save(ignore_permissions=True)
	compute_totals(evaluation)
	evaluation.save(ignore_permissions=True)
	return {"item": item_name, "final_marks": item.final_marks}


def confirm_ai_marks(item_name):
	"""Teacher explicitly accepts AI marks on a flagged item."""

	require_teacher()
	item = frappe.get_doc("AI Education Evaluation Item", item_name)
	frappe.get_doc("AI Education Evaluation", item.parent).check_permission("write")
	item.teacher_confirmed = 1
	item.confirmed_by = frappe.session.user
	item.confirmed_on = now()
	item.save(ignore_permissions=True)
	return {"item": item_name, "confirmed": True}


def _publish_native_assessment_result(evaluation):
	"""Create or update the native Education Drheal Assessment Result after AI approval."""
	sheet = frappe.get_doc("AI Education Answer Sheet", evaluation.answer_sheet)
	if not sheet.assessment_plan or not sheet.employee:
		raise frappe.ValidationError(
			"Answer sheet must be linked to a native Drheal Assessment Plan and Employee."
		)

	result_name = sheet.assessment_result or frappe.db.get_value(
		"Drheal Assessment Result",
		{
			"assessment_plan": sheet.assessment_plan,
			"employee": sheet.employee,
			"docstatus": ["!=", 2],
		},
		"name",
	)
	plan = frappe.get_doc("Drheal Assessment Plan", sheet.assessment_plan)

	if result_name:
		result = frappe.get_doc("Drheal Assessment Result", result_name)
		if result.docstatus == 2:
			raise frappe.ValidationError("Cannot publish into a cancelled native Drheal Assessment Result.")
	else:
		result = frappe.get_doc(
			{
				"doctype": "Drheal Assessment Result",
				"assessment_plan": sheet.assessment_plan,
				"employee": sheet.employee,
				"details": [],
			}
		)

	native_total = float(plan.maximum_assessment_score or 0)
	obtained = min(float(evaluation.obtained_marks or 0), native_total)
	criteria = list(plan.assessment_criteria)
	result.set("details", [])
	if criteria:
		criterion_total = sum(float(row.maximum_score or 0) for row in criteria)
		remaining = obtained
		for index, row in enumerate(criteria):
			maximum = float(row.maximum_score or 0)
			if index == len(criteria) - 1:
				score = round(max(0.0, remaining), 2)
			elif criterion_total:
				score = round(maximum / criterion_total * obtained, 2)
				remaining -= score
			else:
				score = 0.0
			result.append(
				"details",
				{
					"assessment_criteria": row.assessment_criteria,
					"maximum_score": maximum,
					"score": min(score, maximum),
				},
			)
	else:
		raise frappe.ValidationError(
			"The native Drheal Assessment Plan has no assessment criteria for publishing marks."
		)

	result.comment = (
		f"Published from approved AI evaluation {evaluation.name}. "
		f"AI obtained marks: {evaluation.obtained_marks:g}/{evaluation.total_marks:g}."
	)[:500]
	result.flags.ignore_permissions = True
	result.save(ignore_permissions=True)
	if result.docstatus == 0:
		result.flags.ignore_permissions = True
		result.submit()

	sheet.assessment_result = result.name
	sheet.save(ignore_permissions=True)
	return result.name


def approve_evaluation(evaluation_name, comments=""):
	"""Reviewer approval is mandatory before an evaluation can be published."""

	require_reviewer()
	evaluation = frappe.get_doc("AI Education Evaluation", evaluation_name)
	evaluation.check_permission("write")
	if evaluation.evaluation_status not in ("Pending Review", "Under Review"):
		frappe.throw("Only pending or under-review evaluations can be approved.")
	unconfirmed = [item.name for item in evaluation.items if not item.teacher_confirmed]
	if unconfirmed:
		frappe.throw(
			"Confirm or override uncertain marks before approval: " + ", ".join(unconfirmed[:10])
		)
	evaluation.evaluation_status = "Approved"
	evaluation.reviewed_by = frappe.session.user
	evaluation.reviewed_on = now()
	evaluation.teacher_comments = str(comments or "")[:5000]
	evaluation.save(ignore_permissions=True)
	return {"status": "approved", "evaluation": evaluation_name}


def publish_evaluation(evaluation_name):
	require_reviewer()
	evaluation = frappe.get_doc("AI Education Evaluation", evaluation_name)
	evaluation.check_permission("write")
	if evaluation.evaluation_status != "Approved":
		frappe.throw("Only approved evaluations can be published.")
	native_result = _publish_native_assessment_result(evaluation)
	evaluation.evaluation_status = "Published"
	evaluation.published_on = now()
	evaluation.save(ignore_permissions=True)
	return {
		"status": "published",
		"evaluation": evaluation_name,
		"assessment_result": native_result,
	}


__all__ = [
	"anonymous_id",
	"apply_teacher_override",
	"approve_evaluation",
	"compute_totals",
	"enqueue_answer_processing",
	"evaluate_answer_sheet",
	"extract_answer_sheet",
	"process_answer_sheet",
	"publish_evaluation",
	"sanitize_employee_text",
]
