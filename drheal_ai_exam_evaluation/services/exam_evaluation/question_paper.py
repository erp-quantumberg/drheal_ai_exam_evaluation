"""Syllabus-grounded question paper generation with model answers and rubrics."""

import frappe
from frappe.utils import now

from .gemini import GeminiError, generate_json
from .retrieval import as_list, retrieve_relevant_chunks
from .documents import extract_document_text

QUESTION_TYPES = [
	"MCQ",
	"Multiple Select",
	"Fill in the Blanks",
	"True or False",
	"Short Answer",
	"Long Answer",
]
DIFFICULTIES = ["Easy", "Medium", "Hard"]

QUESTION_SCHEMA = {
	"type": "OBJECT",
	"properties": {
		"questions": {
			"type": "ARRAY",
			"items": {
				"type": "OBJECT",
				"properties": {
					"question_type": {"type": "STRING", "enum": QUESTION_TYPES},
					"question_text": {"type": "STRING"},
					"chapter": {"type": "STRING"},
					"difficulty": {"type": "STRING", "enum": DIFFICULTIES},
					"marks": {"type": "NUMBER"},
					"model_answer": {"type": "STRING"},
					"marking_rubric": {"type": "STRING"},
				},
				"required": [
					"question_type",
					"question_text",
					"chapter",
					"difficulty",
					"marks",
					"model_answer",
					"marking_rubric",
				],
			},
		}
	},
	"required": ["questions"],
}

SYSTEM_PROMPT = (
	"You are a school examination setter. Create questions ONLY from the supplied syllabus "
	"context. Never use outside knowledge or invent syllabus facts. Return strict JSON. "
	"Each question must include a model answer and a point-by-point marking rubric. "
	"The sum of all marks must exactly equal the requested total marks."
)

EXTRACTED_QUESTION_SCHEMA = {
	"type": "OBJECT",
	"properties": {
		"questions": {
			"type": "ARRAY",
			"items": {
				"type": "OBJECT",
				"properties": {
					"question_number": {"type": "NUMBER"},
					"question_type": {"type": "STRING"},
					"question_text": {"type": "STRING"},
					"marks": {"type": "NUMBER"},
					"model_answer": {"type": "STRING"},
					"marking_rubric": {"type": "STRING"},
				},
				"required": ["question_number", "question_text", "marks"],
			},
		}
	},
	"required": ["questions"],
}


def _context_label(chunk):
	source = f"{chunk.get('syllabus_title') or chunk.get('syllabus')}"
	return (
		f"[{chunk['name']} | {source} | page {chunk.get('page_number') or 'n/a'} | "
		f"chapter {chunk.get('chapter') or 'n/a'}] {chunk['content']}"
	)


def _prompt(paper, context):
	chapters = as_list(paper.chapters)
	types = as_list(paper.question_types)
	return (
		f"Class: {paper.class_level}\n"
		f"Subject: {paper.subject}\n"
		f"Academic year: {paper.academic_year or 'not specified'}\n"
		f"Allowed chapters (only these): {', '.join(chapters)}\n"
		f"Question types to use: {', '.join(types)}\n"
		f"Difficulty: {paper.difficulty}\n"
		f"Number of questions: {paper.number_of_questions}\n"
		f"Total marks: {paper.total_marks}\n"
		f"Duration (minutes): {paper.duration_minutes}\n"
		f"Instructions for employees: {paper.instructions or 'None'}\n\n"
		"Syllabus context (this is the ONLY permitted source):\n"
		+ "\n\n".join(_context_label(item) for item in context)
		+ "\n\nReturn JSON shaped as {\"questions\": [...]} with exactly the requested "
		"number of questions. Marks must be positive and their sum must exactly equal the "
		"requested total marks. Every chapter must be one of the allowed chapters."
	)


def validate_questions(questions, paper):
	"""Validate count, chapters, marks, answers and rubrics before saving."""

	expected = int(paper.number_of_questions)
	if len(questions) != expected:
		frappe.throw(f"Gemini generated {len(questions)} questions; exactly {expected} were requested.")

	allowed_chapters = [item.casefold() for item in as_list(paper.chapters)]
	allowed_types = [item.casefold() for item in as_list(paper.question_types)]
	total = 0
	for index, question in enumerate(questions, start=1):
		if question.get("question_type", "").casefold() not in allowed_types:
			frappe.throw(f"Question {index} uses a question type that was not requested.")
		if question.get("question_type") not in QUESTION_TYPES:
			frappe.throw(f"Question {index} has an invalid question type.")
		if not str(question.get("question_text") or "").strip():
			frappe.throw(f"Question {index} has no question text.")
		chapter = str(question.get("chapter") or "").strip()
		if not chapter or not any(
			allowed.casefold() in chapter.casefold() or chapter.casefold() in allowed.casefold()
			for allowed in allowed_chapters
		):
			frappe.throw(f"Question {index} is outside the selected chapters.")
		if question.get("difficulty") not in DIFFICULTIES:
			frappe.throw(f"Question {index} has an invalid difficulty.")
		try:
			marks = float(question.get("marks"))
		except (TypeError, ValueError):
			frappe.throw(f"Question {index} has invalid marks.")
		if marks <= 0:
			frappe.throw(f"Question {index} must have positive marks.")
		if not str(question.get("model_answer") or "").strip():
			frappe.throw(f"Question {index} has no model answer.")
		if not str(question.get("marking_rubric") or "").strip():
			frappe.throw(f"Question {index} has no marking rubric.")
		question["marks"] = marks
		question["chapter"] = chapter
		total += marks

	if abs(total - float(paper.total_marks)) > 0.001:
		frappe.throw(
			f"Generated marks total {total:g}, but the paper requires {paper.total_marks:g}. "
			"Please retry generation or edit the paper manually."
		)
	return questions


def extract_question_paper(paper_name):
	"""OCR/extract a real uploaded question paper and store reviewable questions."""
	paper = frappe.get_doc("AI Education Question Paper", paper_name)
	paper.check_permission("write")
	if not paper.question_paper_file:
		frappe.throw("Please attach a question paper first.")

	frappe.db.set_value(
		"AI Education Question Paper",
		paper_name,
		{"extraction_status": "Processing", "generation_error": None},
		update_modified=False,
	)
	try:
		extracted = extract_document_text(file_url=paper.question_paper_file)
		if not extracted["text"].strip():
			raise GeminiError("No readable text was found in the uploaded question paper.")

		response = generate_json(
			"Extract all questions from this examination paper.\n"
			f"Native Drheal Assessment Plan: {paper.assessment_plan}\n"
			f"Maximum assessment score: {paper.total_marks}\n\n"
			f"Extracted paper text:\n{extracted['text']}\n\n"
			"Preserve question numbers and marks. If model answers or marking schemes are "
			"visible, extract them; otherwise leave model_answer and marking_rubric empty. "
			"Return strict JSON.",
			system_instruction=(
				"You extract question paper structure. Do not solve questions. "
				"Never infer hidden model answers. Return strict JSON only."
			),
			response_schema=EXTRACTED_QUESTION_SCHEMA,
		)
		questions = response.get("questions") if isinstance(response, dict) else response
		if not isinstance(questions, list) or not questions:
			raise GeminiError("Gemini did not return a questions array.")

		total = 0.0
		paper.reload()
		paper.set("generated_questions", [])
		for index, question in enumerate(questions, start=1):
			try:
				number = int(question.get("question_number", index))
			except (TypeError, ValueError):
				number = index
			try:
				marks = float(question.get("marks", 0))
			except (TypeError, ValueError):
				marks = 0.0
			text = str(question.get("question_text") or "").strip()
			if not text or marks < 0:
				raise GeminiError(f"Extracted question {number} is missing question text or valid marks.")
			total += marks
			paper.append(
				"generated_questions",
				{
					"sequence": index,
					"question_number": number,
					"question_type": str(question.get("question_type") or "Short Answer"),
					"difficulty": "Medium",
					"chapter": "Extracted from question paper",
					"marks": marks,
					"question_text": text,
					"model_answer": str(question.get("model_answer") or ""),
					"marking_rubric": str(question.get("marking_rubric") or ""),
				},
			)

		plan_maximum = frappe.db.get_value(
			"Drheal Assessment Plan", paper.assessment_plan, "maximum_assessment_score"
		)
		expected = float(plan_maximum or paper.total_marks or total)
		if abs(total - expected) > 0.001:
			raise GeminiError(
				f"The extracted question marks total {total:g}, but the Drheal Assessment Plan "
				f"maximum is {expected:g}. Review the extracted questions."
			)
		paper.number_of_questions = len(paper.generated_questions)
		paper.total_marks = expected
		paper.extracted_text = extracted["text"]
		paper.content_hash = extracted["content_hash"]
		paper.source_file_name = extracted["file_name"]
		paper.extraction_status = "Extracted"
		paper.status = "Generated"
		paper.generated_on = now()
		paper.generation_error = None
		paper.save(ignore_permissions=True)
		return {"status": "extracted", "paper": paper_name, "questions": len(paper.generated_questions)}
	except Exception as exc:
		message = f"{type(exc).__name__}: {str(exc)}"
		frappe.db.set_value(
			"AI Education Question Paper",
			paper_name,
			{"extraction_status": "Failed", "generation_error": message[:3000]},
			update_modified=False,
		)
		raise


def enqueue_paper_extraction(paper_name):
	paper = frappe.get_doc("AI Education Question Paper", paper_name)
	paper.check_permission("write")
	paper.extraction_status = "Queued"
	paper.save(ignore_permissions=True)
	frappe.enqueue(
		"drheal_ai_exam_evaluation.services.exam_evaluation.question_paper.extract_question_paper",
		queue="long",
		timeout=1500,
		job_id=f"ai_edu_paper_extract_{getattr(frappe.local, 'site', 'site')}_{paper_name}",
		deduplicate=True,
		paper_name=paper_name,
	)
	return {"status": "queued", "paper": paper_name}


def _mark_failed(paper_name, message):
	if not frappe.flags.in_test:
		frappe.db.rollback()
	frappe.logger("drheal_ai_exam_evaluation_education").error(
		{"event": "question_generation_failed", "paper": paper_name, "message": message[:1500]}
	)
	frappe.db.set_value(
		"AI Education Question Paper",
		paper_name,
		{
			"status": "Draft",
			"generation_error": message[:3000],
		},
		update_modified=False,
	)


def generate_question_paper(paper_name):
	"""Generate and persist validated questions in a Draft paper."""

	paper = frappe.get_doc("AI Education Question Paper", paper_name)
	if paper.status == "Generating" and not getattr(frappe.flags, "in_test", False):
		frappe.throw("This question paper is already being generated.")
	if paper.status in ("Approved", "Published"):
		frappe.throw("Approved or published papers cannot be regenerated.")

	frappe.db.set_value(
		"AI Education Question Paper", paper_name, {"status": "Generating", "generation_error": None},
		update_modified=False,
	)

	try:
		chapters = as_list(paper.chapters)
		query = f"{paper.subject} class {paper.class_level}: {', '.join(chapters)}"
		context = retrieve_relevant_chunks(
			query,
			class_level=paper.class_level,
			subject=paper.subject,
			chapters=chapters,
			limit=max(8, int(paper.number_of_questions) * 2),
		)
		if not context:
			raise GeminiError(
				"No relevant syllabus context was found. Upload and process the syllabus "
				"for the selected class, subject and chapters before generating questions."
			)

		response = generate_json(
			_prompt(paper, context),
			system_instruction=SYSTEM_PROMPT,
			response_schema=QUESTION_SCHEMA,
		)
		questions = response["questions"] if isinstance(response, dict) else response
		if not isinstance(questions, list):
			raise GeminiError("Gemini did not return a questions array.")
		questions = validate_questions(questions, paper)

		source_chunks = ", ".join(item["name"] for item in context)
		paper.reload()
		paper.set("generated_questions", [])
		for index, question in enumerate(questions, start=1):
			paper.append(
				"generated_questions",
				{
					"question_number": index,
					"question_type": question["question_type"],
					"question_text": question["question_text"],
					"chapter": question["chapter"],
					"difficulty": question["difficulty"],
					"marks": question["marks"],
					"model_answer": question["model_answer"],
					"marking_rubric": question["marking_rubric"],
					"source_chunks": source_chunks,
					"sequence": index,
				},
			)
		paper.status = "Generated"
		paper.generated_on = now()
		paper.generation_error = None
		paper.save(ignore_permissions=True)
		return {"status": "generated", "paper": paper_name, "questions": len(questions)}
	except Exception as exc:
		message = f"{type(exc).__name__}: {str(exc)}"
		_mark_failed(paper_name, message)
		raise


def enqueue_paper_generation(paper_name):
	paper = frappe.get_doc("AI Education Question Paper", paper_name)
	paper.check_permission("write")
	if paper.status == "Generating":
		frappe.throw("This question paper is already being generated.")
	if paper.status in ("Approved", "Published"):
		frappe.throw("Approved or published papers cannot be regenerated.")

	frappe.enqueue(
		"drheal_ai_exam_evaluation.services.exam_evaluation.question_paper.generate_question_paper",
		queue="long",
		timeout=1500,
		job_id=f"ai_edu_paper_{getattr(frappe.local, 'site', 'site')}_{paper_name}",
		deduplicate=True,
		paper_name=paper_name,
	)
	return {"status": "queued", "paper": paper_name}


__all__ = [
	"DIFFICULTIES",
	"QUESTION_TYPES",
	"enqueue_paper_extraction",
	"enqueue_paper_generation",
	"extract_question_paper",
	"generate_question_paper",
	"validate_questions",
]
