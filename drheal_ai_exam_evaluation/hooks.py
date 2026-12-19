app_name = "drheal_ai_exam_evaluation"
app_title = "Drheal AI Exam Evaluation"
app_publisher = "Drheal"
app_description = "Employee assessment and AI evaluation."
app_email = ""
app_license = "mit"

required_apps = ["erpnext"]

app_include_css = [
    "/assets/drheal_ai_exam_evaluation/css/ai_exam_evaluation.css",
    "/assets/drheal_ai_exam_evaluation/css/question_paper_generator.css",
]

fixtures = [
    {"dt": "Custom Field", "filters": [["name", "in", ['Drheal Assessment Plan-custom_question_paper', 'Drheal Assessment Plan-custom_question_paper_status', 'Drheal Assessment Plan-custom_reference_answer_file', 'Drheal Assessment Plan-custom_question_count', 'Drheal Assessment Plan-custom_question_data', 'Drheal Assessment Plan-custom_ai_evaluation_instructions', 'Drheal Assessment Plan-custom_question_paper_hash', 'Drheal Assessment Plan-custom_question_paper_error', 'Drheal Assessment Plan-custom_question_paper_job_id', 'Drheal Assessment Plan-custom_syllabus_file', 'Drheal Assessment Plan-custom_model_question_count', 'Drheal Assessment Plan-custom_model_paper_status', 'Drheal Assessment Plan-custom_model_paper_error', 'Drheal Assessment Plan-custom_model_paper_job_id', 'Drheal Assessment Plan-custom_generated_model_paper', 'Drheal Assessment Result-custom_answer_sheet', 'Drheal Assessment Result-custom_ai_evaluation_status', 'Drheal Assessment Result-custom_ai_marks', 'Drheal Assessment Result-custom_ai_review_question_count', 'Drheal Assessment Result-custom_ai_total_marks', 'Drheal Assessment Result-custom_ai_percentage', 'Drheal Assessment Result-custom_ai_feedback', 'Drheal Assessment Result-custom_ai_evaluation_details', 'Drheal Assessment Result-custom_ai_evaluated_on', 'Drheal Assessment Result-custom_ai_reviewed_by', 'Drheal Assessment Result-custom_ai_reviewed_on', 'Drheal Assessment Result-custom_ai_error', 'Drheal Assessment Result-custom_ai_job_id', 'Drheal Assessment Result-custom_ai_review_mode', 'Drheal Assessment Result-custom_ai_evaluator', 'Drheal Assessment Result-custom_ai_requires_moderation', 'Drheal Assessment Result-custom_ai_moderated_by', 'Drheal Assessment Result-custom_ai_moderated_on', 'Drheal Assessment Result-custom_ai_preprocessed_pages', 'Drheal Assessment Result-custom_ai_preprocessing_status', 'Drheal Assessment Result-custom_ai_preprocessing_error', 'Drheal Assessment Result-custom_ai_reevaluation_history', 'Drheal Assessment Result-custom_ai_reevaluation_status', 'Drheal Assessment Result-custom_ai_reevaluation_progress', 'Drheal Assessment Result-custom_ai_reevaluation_job_id', 'Drheal Assessment Result-custom_ai_reevaluation_error', 'Drheal Assessment Result-custom_ai_final_approved_marks', 'Drheal Assessment Result-custom_ai_final_approved_total_marks', 'Drheal Assessment Result-custom_ai_final_approved_by', 'Drheal Assessment Result-custom_ai_final_approved_on']]]},
    {"dt": "Role", "filters": [["name", "in", ['Exam Controller', 'Head Examiner', 'Evaluator']]]},
]
