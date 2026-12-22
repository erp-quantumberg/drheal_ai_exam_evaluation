"""AI Exam Evaluation page endpoints, implemented within this app."""

import io
import json
import re
import zipfile
import frappe
from pypdf import PdfReader, PdfWriter
from frappe.utils import cint, flt, now
from frappe.utils.file_manager import save_file
from . import evaluation as evaluation_service
from . import ingestion as ingestion_service
from . import native_workflow
from . import reevaluation as reevaluation_service
from . import model_paper as model_paper_service
from . import preprocessing as preprocessing_service
from . import question_paper as paper_service
from . import retrieval
from .documents import get_file_document, validate_upload
from .permissions import check_doc, check_doctype, require_reviewer, require_teacher, require_user
from .settings import get_max_file_size_mb

@frappe.whitelist()
def get_filter_options():
	require_user()
	for doctype in ("Employee Group", "Employee", "Drheal Assessment Plan"):
		check_doctype(doctype, "read")
	return {
		"employee_groups": frappe.get_list("Employee Group", fields=["name", "employee_group_name"], order_by="employee_group_name", limit_page_length=500),
		"employees": frappe.get_list("Employee", filters={"status": "Active"}, fields=["name", "employee_name", "department"], order_by="employee_name", limit_page_length=1000),
		"departments": frappe.get_list("Department", fields=["name"], order_by="name", limit_page_length=500),
		"assessment_plans": frappe.get_list(
			"Drheal Assessment Plan",
			fields=["name", "assessment_name", "department", "employee_group", "maximum_assessment_score", "custom_question_paper", "custom_question_paper_status", "custom_reference_answer_file"],
			order_by="modified desc",
			limit_page_length=500,
		),
	}


@frappe.whitelist()
def get_model_paper_generator_data(employee_group=None, assessment_plan=None):
	return model_paper_service.get_generator_dashboard(employee_group, assessment_plan)


@frappe.whitelist()
def generate_model_papers(assessment_plan, syllabus_file=None, syllabus_files=None, paper_count=1, question_count=10,
		duration_minutes=60, question_types=None, difficulty_distribution=None, question_type_counts=None,
		question_type_marks=None, question_difficulties=None):
	return model_paper_service.generate_model_papers(
		assessment_plan, syllabus_file, paper_count, question_count,
		duration_minutes, question_types, difficulty_distribution, question_type_counts, question_type_marks,
		syllabus_files=syllabus_files,
		question_difficulties=question_difficulties,
	)


@frappe.whitelist()
def retry_model_paper_generation(paper_name):
	return model_paper_service.retry_model_paper_generation(paper_name)


@frappe.whitelist()
def extract_syllabus_topics(syllabus_file):
	return model_paper_service.extract_syllabus_topics(syllabus_file)


@frappe.whitelist()
def use_model_paper_for_plan(paper_name):
	return model_paper_service.use_model_paper_for_plan(paper_name)


@frappe.whitelist()
def get_model_paper(paper_name):
	return model_paper_service.get_model_paper(paper_name)


@frappe.whitelist()
def upload_answer_sheets(assessment_result=None, file_urls=None, assessment_plan=None, employee=None):
	"""Combine selected PDF/image files into an employee's assessment result."""
	require_teacher()
	if isinstance(file_urls, str):
		file_urls = frappe.parse_json(file_urls)
	file_urls = list(file_urls or [])
	if not file_urls:
		frappe.throw("Select at least one PDF or image answer sheet.")
	if len(file_urls) > 30:
		frappe.throw("You can upload at most 30 answer sheet files at once.")
	if assessment_result:
		result = check_doc(frappe.get_doc("Drheal Assessment Result", assessment_result), "write")
		if assessment_plan and result.assessment_plan != assessment_plan:
			frappe.throw("The Assessment Result does not belong to the selected Assessment Plan.")
		if employee and result.employee != employee:
			frappe.throw("The Assessment Result does not belong to the selected Employee.")
	else:
		if not assessment_plan or not employee:
			frappe.throw("Select an Employee and Assessment Plan before uploading answer sheets.")
		result = _get_or_create_native_result(assessment_plan, employee)
	writer = PdfWriter()
	total_bytes = 0
	source_file_docs = []
	for file_url in file_urls:
		file_doc = get_file_document(file_url)
		source_file_docs.append(file_doc)
		data = file_doc.get_content()
		if isinstance(data, str): data = data.encode("utf-8")
		extension, _mime_type = validate_upload(file_doc.file_name, data)
		if extension not in (".pdf", ".png", ".jpg", ".jpeg"):
			frappe.throw("Answer sheets must be PDF, PNG or JPEG files.")
		total_bytes += len(data)
		if total_bytes > 100 * 1024 * 1024:
			frappe.throw("The combined answer sheets exceed the 100 MB limit.")
		if extension == ".pdf":
			try:
				reader = PdfReader(io.BytesIO(data), strict=True)
				if reader.is_encrypted: frappe.throw(f"Remove the password from {file_doc.file_name} before uploading.")
				for page in reader.pages: writer.add_page(page)
			except Exception as exc:
				if isinstance(exc, frappe.ValidationError): raise
				frappe.throw(f"Could not read {file_doc.file_name} as a PDF.")
		else:
			try:
				from PIL import Image
				image = Image.open(io.BytesIO(data)).convert("RGB")
				image_pdf = io.BytesIO(); image.save(image_pdf, format="PDF")
				for page in PdfReader(io.BytesIO(image_pdf.getvalue())).pages: writer.add_page(page)
			except Exception: frappe.throw(f"Could not read {file_doc.file_name} as an image.")
	if not writer.pages: frappe.throw("The selected files do not contain any answer sheet pages.")
	merged = io.BytesIO(); writer.write(merged)
	attached_file = save_file(f"{result.employee or result.name}-answer-sheets.pdf", merged.getvalue(), "Drheal Assessment Result", result.name, is_private=1)
	for source_file in source_file_docs:
		frappe.db.set_value("File", source_file.name, {"attached_to_doctype": "Drheal Assessment Result", "attached_to_name": result.name})
	frappe.db.set_value("Drheal Assessment Result", result.name, {
		"custom_answer_sheet": attached_file.file_url, "custom_ai_evaluation_status": "Not Started",
		"custom_ai_review_question_count": 0, "custom_ai_marks": 0, "custom_ai_total_marks": 0,
		"custom_ai_percentage": 0, "custom_ai_feedback": None, "custom_ai_evaluation_details": None,
		"custom_ai_error": None, "custom_ai_job_id": None, "custom_ai_reviewed_by": None,
		"custom_ai_reviewed_on": None, "custom_ai_evaluated_on": None, "custom_ai_review_mode": None,
		"custom_ai_preprocessed_pages": None, "custom_ai_preprocessing_status": "Not Started",
		"custom_ai_preprocessing_error": None,
	})
	return {"status": "uploaded", "assessment_result": result.name, "file_url": attached_file.file_url, "source_file_count": len(file_urls), "page_count": len(writer.pages)}


def _get_or_create_native_result(assessment_plan, employee):
	plan = check_doc(frappe.get_doc("Drheal Assessment Plan", assessment_plan), "read")
	check_doc(frappe.get_doc("Employee", employee), "read")
	if plan.employee_group and not frappe.db.exists("Employee Group Table", {"parent": plan.employee_group, "employee": employee}):
		frappe.throw("The selected Employee is not a member of this Assessment Plan's Employee Group.")
	rows = frappe.get_list("Drheal Assessment Result", filters={"assessment_plan": plan.name, "employee": employee, "docstatus": ["!=", 2]}, fields=["name"], limit_page_length=1)
	if rows: return check_doc(frappe.get_doc("Drheal Assessment Result", rows[0].name), "write")
	check_doctype("Drheal Assessment Result", "create")
	if not plan.assessment_criteria: frappe.throw("The Assessment Plan has no criteria to initialize an Assessment Result.")
	doc = frappe.new_doc("Drheal Assessment Result")
	doc.update({"assessment_plan": plan.name, "employee": employee, "employee_group": plan.employee_group,
		"department": plan.department, "maximum_score": plan.maximum_assessment_score,
		"details": [{"assessment_criteria": row.assessment_criteria, "maximum_score": row.maximum_score, "score": 0} for row in plan.assessment_criteria]})
	doc.insert()
	return check_doc(doc, "write")


def _match_employee_from_filename(filename, employees):
	stem = re.sub(r"[^a-z0-9]+", "", filename.rsplit("/", 1)[-1].rsplit(".", 1)[0].casefold())
	candidates = {}
	for employee in employees:
		for alias in (employee.employee, employee.employee_name or ""):
			normalized = re.sub(r"[^a-z0-9]+", "", alias.casefold())
			if len(normalized) >= 3 and stem.startswith(normalized): candidates[employee.employee] = max(candidates.get(employee.employee, 0), len(normalized))
	if not candidates: return None
	sorted_candidates = sorted(((length, employee) for employee, length in candidates.items()), reverse=True)
	if len(sorted_candidates) > 1 and sorted_candidates[0][0] == sorted_candidates[1][0]: return None
	return sorted_candidates[0][1]


@frappe.whitelist()
def bulk_upload_answer_sheets(assessment_plan, file_url):
	"""Import ZIP entries named with the Employee ID or Employee Name."""
	require_teacher()
	plan = check_doc(frappe.get_doc("Drheal Assessment Plan", assessment_plan), "read")
	if not plan.employee_group: frappe.throw("Bulk upload requires an Assessment Plan with an Employee Group.")
	file_doc = get_file_document(file_url)
	if not file_doc.file_name.lower().endswith(".zip"): frappe.throw("Select a ZIP archive of employee answer sheets.")
	archive_content = file_doc.get_content()
	if isinstance(archive_content, str): archive_content = archive_content.encode("utf-8")
	if len(archive_content) > get_max_file_size_mb() * 1024 * 1024: frappe.throw(f"The ZIP archive exceeds the {get_max_file_size_mb()} MB upload limit.")
	try: archive = zipfile.ZipFile(io.BytesIO(archive_content))
	except zipfile.BadZipFile: frappe.throw("The uploaded file is not a valid ZIP archive.")
	employees = frappe.get_all("Employee Group Table", filters={"parent": plan.employee_group}, fields=["employee", "employee_name"], order_by="idx asc", limit_page_length=1000)
	if not employees: frappe.throw("No employees are in this Employee Group.")
	members = [item for item in archive.infolist() if not item.is_dir()]
	if len(members) > 200: frappe.throw("A ZIP archive can contain at most 200 answer sheets.")
	if sum(item.file_size for item in members) > 250 * 1024 * 1024: frappe.throw("The uncompressed answer sheets exceed the 250 MB import limit.")
	uploaded, skipped, seen_employees = [], [], set()
	for item in members:
		filename = item.filename
		if filename.startswith("/") or ".." in filename.replace("\\", "/").split("/"):
			skipped.append({"file": filename, "reason": "unsafe_path"}); continue
		employee_id = _match_employee_from_filename(filename, employees)
		if not employee_id: skipped.append({"file": filename, "reason": "employee_not_matched"}); continue
		if employee_id in seen_employees: skipped.append({"file": filename, "reason": "duplicate_employee"}); continue
		base_name = filename.rsplit("/", 1)[-1]
		try:
			data = archive.read(item); validate_upload(base_name, data)
		except (frappe.ValidationError, RuntimeError, zipfile.BadZipFile) as exc:
			skipped.append({"file": filename, "reason": str(exc)[:250]}); continue
		result = _get_or_create_native_result(plan.name, employee_id)
		attached_file = save_file(base_name, data, "Drheal Assessment Result", result.name, is_private=1)
		frappe.db.set_value("Drheal Assessment Result", result.name, {"custom_answer_sheet": attached_file.file_url, "custom_ai_evaluation_status": "Not Started", "custom_ai_review_question_count": 0, "custom_ai_marks": 0, "custom_ai_total_marks": 0, "custom_ai_percentage": 0, "custom_ai_feedback": None, "custom_ai_evaluation_details": None, "custom_ai_error": None, "custom_ai_job_id": None, "custom_ai_reviewed_by": None, "custom_ai_reviewed_on": None, "custom_ai_evaluated_on": None, "custom_ai_review_mode": None, "custom_ai_preprocessed_pages": None, "custom_ai_preprocessing_status": "Not Started", "custom_ai_preprocessing_error": None})
		uploaded.append({"employee": employee_id, "assessment_result": result.name}); seen_employees.add(employee_id)
	return {"status": "uploaded", "assessment_plan": plan.name, "uploaded": uploaded, "skipped": skipped}


@frappe.whitelist()
def dashboard_data(filters=None):
	if isinstance(filters, str):
		import json
		filters = json.loads(filters or "{}")
	return native_workflow.dashboard_data(filters or {})

@frappe.whitelist()
def generate_native_evaluation(assessment_plan, mode, employee=None, retry_queued=0, force=0, evaluation_rubric=None):
	if isinstance(evaluation_rubric, str):
		try:
			evaluation_rubric = json.loads(evaluation_rubric)
		except (TypeError, ValueError):
			frappe.throw("Evaluation rubric values are invalid.")
	evaluation_rubric = native_workflow.validate_evaluation_rubric(evaluation_rubric or {})
	return native_workflow.generate_ai_evaluation(
		assessment_plan,
		mode,
		employee=employee,
		retry_queued=bool(cint(retry_queued)),
		force=bool(cint(force)),
		evaluation_rubric=evaluation_rubric,
	)

@frappe.whitelist()
def get_native_result_roster(assessment_plan, mode, employee=None):
	return native_workflow.get_result_roster(assessment_plan, mode, employee)


@frappe.whitelist(methods=["POST"])
def extract_native_question_paper(assessment_plan, retry_queued=0, force=0):
	return native_workflow.enqueue_assessment_plan_paper(
		assessment_plan,
		retry_queued=bool(cint(retry_queued)),
		force=bool(cint(force)),
	)

@frappe.whitelist()
def get_cohort_analysis(assessment_plan):
	require_teacher()
	return native_workflow.get_cohort_analysis(assessment_plan)

@frappe.whitelist()
def get_native_result_review(assessment_result):
	review = native_workflow.get_result_review(assessment_result)
	result = check_doc(frappe.get_doc("Drheal Assessment Result", assessment_result), "read")
	review["reevaluation"] = reevaluation_service.get_review_state(result)
	return review


@frappe.whitelist(methods=["POST"])
def start_native_reevaluation(assessment_result, evaluator_instructions=None):
	return reevaluation_service.enqueue_reevaluation(
		assessment_result,
		deduction_rules={},
		evaluator_instructions=evaluator_instructions,
	)


@frappe.whitelist(methods=["POST"])
def start_native_group_reevaluation(assessment_plan, evaluator_instructions=None):
	return reevaluation_service.enqueue_reevaluation_group(
		assessment_plan,
		deduction_rules={},
		evaluator_instructions=evaluator_instructions,
	)


@frappe.whitelist(methods=["POST"])
def save_native_reevaluation(assessment_result, revision_number):
	return reevaluation_service.save_reevaluation(assessment_result, revision_number)


@frappe.whitelist(methods=["POST"])
def approve_native_reevaluation(assessment_result, revision_number):
	return reevaluation_service.approve_reevaluation(assessment_result, revision_number)


@frappe.whitelist()
def prepare_native_answer_sheet_pages(assessment_result):
	require_teacher()
	check_doc(frappe.get_doc("Drheal Assessment Result", assessment_result), "write")
	return preprocessing_service.enqueue_assessment_result_preprocessing(assessment_result)

@frappe.whitelist()
def review_native_result(assessment_result, question_changes=None, approve=0):
	return native_workflow.review_result(
		assessment_result,
		question_changes=question_changes,
		approve=bool(cint(approve)),
	)

