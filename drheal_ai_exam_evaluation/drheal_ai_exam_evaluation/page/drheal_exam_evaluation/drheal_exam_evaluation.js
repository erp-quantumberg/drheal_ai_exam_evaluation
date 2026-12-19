frappe.pages["drheal-exam-evaluation"].on_page_load = function (wrapper) {
	const loggedInName = frappe.session?.user_fullname || frappe.boot?.user?.full_name || frappe.session?.user || __("User");
	const loggedInInitial = String(loggedInName).trim().charAt(0).toUpperCase() || "U";
	const esc = value => frappe.utils.escape_html(value == null ? "" : String(value));
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Drheal Exam Evaluation"),
		single_column: true,
	});

	page.main.html(`<div class="qae-page">
		<header class="qae-header">
			<div class="qae-title"><span class="qae-title-icon">✿</span><div>
				<h1>${__("Drheal Exam Evaluation")}</h1>
				<p>${__("Evaluate employee assessments with AI, review results, and approve marks.")}</p>
			</div></div>
			<div class="qae-account" title="${esc(frappe.session?.user || loggedInName)}"><span class="qae-avatar">${esc(loggedInInitial)}</span><span class="qae-account-name">${esc(loggedInName)}</span></div>
		</header>
		<section class="qae-context"></section>
		<section class="qae-cohort-dashboard"></section>
		<div class="qae-layout">
			<aside class="qae-roster-panel"></aside>
			<main class="qae-review-panel"><div class="qae-loading">${__("Loading assessments...")}</div></main>
		</div>
		<div class="qae-dialog-host"></div>
	</div>`);

	const root = page.main.find(".qae-page");
	const state = {
		options: {},
		data: {},
		cohort: null,
		previewProcessingFor: null,
		pagesExpandedFor: null,
		filters: {},
		roster: [],
		selectedEmployee: null,
		review: null,
		questionIndex: 0,
		reviewDirty: false,
		dirtyQuestions: new Set(),
		search: "",
	};
	const num = value => Number(value || 0).toLocaleString();
	const reevaluationMistakes = [
		["missing_diagram", __("Missing diagram")],
		["incorrect_diagram", __("Incorrect diagram")],
		["incomplete_answer", __("Incomplete answer")],
		["missing_important_points", __("Missing important points")],
		["incorrect_explanation", __("Incorrect explanation")],
		["wrong_answer", __("Wrong answer")],
		["missing_steps_procedure", __("Missing steps/procedure")],
		["incorrect_labelling", __("Incorrect labelling")],
	];
	const call = (method, args, success, failure) => frappe.call({
		method: `drheal_ai_exam_evaluation.services.exam_evaluation.api.${method}`,
		args,
		callback(response) {
			if (response.message !== undefined && success) success(response.message);
		},
		error(response) {
			if (failure) failure(response);
		},
	});

	function notify(message, indicator = "green") {
		frappe.show_alert({message, indicator});
	}

	function plan() {
		return (state.options.assessment_plans || []).find(item => item.name === state.filters.assessment_plan);
	}

	function currentEmployee() {
		return state.roster.find(item => item.employee === state.selectedEmployee);
	}

	function planOptions() {
		return (state.options.assessment_plans || []).filter(item =>
			!state.filters.employee_group || item.employee_group === state.filters.employee_group
		);
	}

	function selectedLabel(name, field) {
		const item = (state.options[field] || []).find(row => row.name === name);
		return item ? (item.course_name || item.employee_group_name || item.name) : name;
	}

	function renderContext() {
		const selectedPlan = plan();
		const visiblePlans = planOptions();
		const groups = state.options.employee_groups || [];
		root.find(".qae-context").html(`<label>${__("Employee Group")}<select class="qae-filter-group"><option value="">${__("All employee groups")}</option>
			${groups.map(item => `<option value="${esc(item.name)}" ${(state.filters.employee_group || selectedPlan?.employee_group) === item.name ? "selected" : ""}>${esc(item.employee_group_name || item.name)}</option>`).join("")}</select></label>
			<label>${__("Assessment Plan")}<select class="qae-filter-plan"><option value="">${__("Select assessment")}</option>${visiblePlans.map(item => `<option value="${esc(item.name)}" ${item.name === selectedPlan?.name ? "selected" : ""}>${esc(item.assessment_name || item.name)}</option>`).join("")}</select></label>
			<div class="qae-reference-plan">
				<span class="qae-context-label">${__("Official Answers")}</span>
				<span class="qae-reference-value">${selectedPlan?.custom_reference_answer_file ? `<a href="${esc(selectedPlan.custom_reference_answer_file)}" target="_blank" rel="noopener">${__("View uploaded answers")} ↗</a>` : `<span>${__("Upload answers on the Assessment Plan before evaluation")}</span>`}</span>
			</div>
			<button class="btn btn-default qae-refresh-data" type="button" title="${__("Refresh employees and evaluation results")}">↻ ${__("Refresh")}</button>`);
		bindContext();
	}

	function renderCohort() {
		const cohort = state.cohort;
		if (!cohort) {
			root.find(".qae-cohort-dashboard").empty();
			return;
		}
		root.find(".qae-cohort-dashboard").html(`<details class="qae-cohort"><summary>${__('Cohort Analysis')} · ${esc(cohort.completed_evaluations)} ${__('approved evaluations')}</summary>
			<div class="qae-cohort-metrics"><span>${__('Approved employees')}: <b>${esc(cohort.approved_employees || 0)}</b></span><span>${__('Passed')}: <b>${esc(cohort.passed_employees || 0)}</b></span><span>${__('Failed')}: <b>${esc(cohort.failed_employees || 0)}</b> <small>(${esc(cohort.pass_threshold_percentage ?? 50)}% ${__('pass threshold')})</small></span><span>${__('Employee Group')}: <b>${esc(cohort.class || '—')}</b></span><span>${__('Department')}: <b>${esc(cohort.department || '—')}</b></span><span>${__('Average marks')}: <b>${cohort.average_class_marks == null ? '—' : `${esc(cohort.average_class_marks)} / ${esc(cohort.average_maximum_marks ?? '—')}`}</b></span><span>${__('Average percentage')}: <b>${cohort.average_class_percentage == null ? '—' : `${esc(cohort.average_class_percentage)}%`}</b></span></div>
			${cohort.weak_topics?.length ? `<h4>${__('Topics needing support')}</h4><ul>${cohort.weak_topics.map(topic => `<li><b>${esc(topic.topic)}</b> · ${esc(topic.employees_struggling)} ${__('employees')} · ${esc(topic.recommendation)}</li>`).join('')}</ul>` : cohort.topic_analysis_available ? `<p>${__('No weak topics identified from approved results.')}</p>` : `<p>${__('Topic analysis is unavailable because approved evaluations have no syllabus evidence.')}</p>`}
			<h4>${__('Commonly missed questions')}</h4>${cohort.commonly_incorrect_questions?.length ? `<p>${cohort.commonly_incorrect_questions.map(item => `Q${esc(item.question_number)} (${esc(item.employees)}/${esc(item.evaluated_employees)} ${__('employees')}, ${esc(item.percentage)}%)`).join(' · ')}</p>` : `<p>${__('No question was missed by multiple approved employees.')}</p>`}
			${cohort.common_misconceptions?.length ? `<h4>${__('Common misconceptions')}</h4><ul>${cohort.common_misconceptions.map(item => `<li>${esc(item.description)} (${esc(item.count)})</li>`).join('')}</ul>` : ''}
			${cohort.employees_needing_support?.length ? `<h4>${__('Below pass threshold')}</h4><p>${cohort.employees_needing_support.map(item => `${esc(item.employee_name || item.employee)} (${esc(item.percentage)}%, ${__('below')} ${esc(cohort.pass_threshold_percentage ?? 50)}%)`).join(' · ')}</p>` : ''}</details>`);
	}

	function renderRoster() {
		const filtered = state.roster.filter(row => {
			const query = state.search.trim().toLowerCase();
			return !query || `${row.employee} ${row.employee_name || ""} ${row.employee || ""}`.toLowerCase().includes(query);
		});
		const completedRows = state.roster.filter(row =>
			row.assessment_result
			&& ["Pending Review", "Approved", "Completed"].includes(row.status)
			&& !["Queued", "Processing", "Ready to Save"].includes(row.reevaluation_status)
		);
		const selectedGroup = state.filters.employee_group || plan()?.employee_group;
		root.find(".qae-roster-panel").html(`<div class="qae-roster-head">
				<div><h2>${__("Employees")} ${selectedGroup ? `<small>(${esc(selectedLabel(selectedGroup, "employee_groups"))})</small>` : ""}</h2><b>${num(state.roster.length)}</b></div>
				<input class="qae-roster-search" type="search" placeholder="${__("Search by Employee ID or Name")}" value="${esc(state.search)}">
			</div>
			<div class="qae-roster-table"><div class="qae-roster-columns"><span>${__("Employee ID")}</span><span>${__("Employee Name")}</span><span>${__("Status")}</span></div>
			${filtered.map(row => `<button class="qae-roster-row ${row.employee === state.selectedEmployee ? "active" : ""}" data-employee="${esc(row.employee)}">
				<span>${esc(row.employee || row.employee)}</span><strong>${esc(row.employee_name || row.employee)}</strong>
				<span class="qae-roster-status"><span class="qae-status qae-status-${esc(String(row.status || "Pending").toLowerCase().replace(/\s+/g, "-"))}">${esc(row.status || __("Pending"))}</span>
					${["Queued", "Processing", "Ready to Save"].includes(row.reevaluation_status) ? `<small class="qae-reevaluation-row-status">${__("Re-evaluation")}: ${esc(row.reevaluation_status)}${row.reevaluation_progress ? ` · ${esc(row.reevaluation_progress)}` : ""}</small>` : ""}</span>
			</button>`).join("") || `<div class="qae-empty">${state.filters.assessment_plan ? __("No employees found.") : __("Select an Drheal Assessment Plan.")}</div>`}
			</div>
			<div class="qae-roster-footer">
				<button class="btn btn-default qae-upload-roster">${__("Upload Answer Sheets")}</button>
				<button class="btn btn-default qae-upload-zip">${__("Bulk ZIP Upload")}</button>
				<button class="btn btn-primary qae-evaluate-group">${__("Generate AI Evaluations")}</button>
				<button class="btn btn-default qae-reevaluate-group" ${completedRows.length ? "" : "disabled"}>${__("Re-evaluate All Completed")}</button>
			</div>
			<div class="qae-upload-result" aria-live="polite"></div>`);
		root.find(".qae-roster-search").on("input", function () {
			state.search = $(this).val();
			const cursor = this.selectionStart;
			renderRoster();
			const input = root.find(".qae-roster-search").get(0);
			input.focus();
			input.setSelectionRange(cursor, cursor);
		});
		root.find(".qae-roster-row").on("click", function () {
			selectEmployee($(this).data("employee"));
		});
		root.find(".qae-upload-roster").on("click", () => openUploader(false));
		root.find(".qae-upload-zip").on("click", () => openUploader(true));
		root.find(".qae-evaluate-group").on("click", () => runEvaluation(null));
		root.find(".qae-reevaluate-group").on("click", () => startGroupReevaluation(completedRows));
	}

	function startGroupReevaluation(completedRows) {
		const selectedPlan = plan();
		if (!selectedPlan) return;
		if (!selectedPlan.custom_reference_answer_file) {
			frappe.msgprint(__("Upload the official answers on the selected Drheal Assessment Plan before re-evaluation."));
			return;
		}
		if (!completedRows.length) {
			frappe.msgprint(__("There are no completed employee evaluations to re-evaluate."));
			return;
		}
		const selectedRow = completedRows.find(row => row.employee === state.selectedEmployee);
		const sampleRow = selectedRow || completedRows[0];
		if (state.review?.name === sampleRow.assessment_result && state.review.details?.questions?.length) {
			openReevaluationDialog(state.review, true);
			return;
		}
		call("get_native_result_review", {assessment_result: sampleRow.assessment_result}, review => {
			if (!review?.details?.questions?.length) {
				frappe.msgprint(__("The selected plan has no question-wise evaluation details to re-evaluate."));
				return;
			}
			openReevaluationDialog(review, true);
		});
	}

	function sourceLabel(source) {
		return [source.chapter, source.topic, source.page_number ? `${__("Page")} ${source.page_number}` : ""]
			.filter(Boolean).join(" · ");
	}

	function renderReevaluationPanel(review) {
		const history = review.reevaluation_history || [];
		const latest = review.latest_reevaluation || history.at(-1);
		const latestRevisionNumber = latest?.revision_number;
		const status = review.reevaluation_status || "Not Started";
		const pending = ["Queued", "Processing"].includes(status);
		if (!history.length && !pending && !review.reevaluation_error) return "";
		const revisions = [...history].reverse().map(revision => {
			const questionRows = (revision.questions || []).map(item => {
				const deductions = (item.applied_deductions || []).map(deduction =>
					`<li><b>${esc(deduction.mistake_label || deduction.mistake_type)} · −${esc(deduction.deduction_marks)}</b> ${esc(deduction.explanation || "")}</li>`
				).join("");
				const criteria = (item.criterion_wise_marks || []).map(criterion =>
					`<li>${esc(criterion.criterion)}: ${esc(criterion.awarded_marks)} / ${esc(criterion.maximum_marks)} · ${esc(criterion.explanation || "")}</li>`
				).join("");
				return `<tr><td>Q${esc(item.question_number)}</td><td>${esc(item.original_ai_marks)} / ${esc(item.maximum_marks)}</td><td>${esc(item.ai_awarded_marks ?? item.original_ai_marks)} / ${esc(item.maximum_marks)}</td><td>${esc(item.total_deductions || 0)}</td><td><b>${esc(item.final_question_marks)} / ${esc(item.maximum_marks)}</b></td><td>${deductions ? `<ul>${deductions}</ul>` : esc(item.deduction_explanation || __("No deductions applied."))}${criteria ? `<details><summary>${__("Criterion-wise marks")}</summary><ul>${criteria}</ul></details>` : ""}</td></tr>`;
			}).join("");
			const saved = revision.status === "Saved";
			const ready = revision.status === "Ready to Save";
			return `<details class="qae-reevaluation-revision" ${Number(revision.revision_number) === Number(latestRevisionNumber) ? "open" : ""}>
				<summary>${__("Revision")} ${esc(revision.revision_number)} · ${esc(revision.status)} · ${esc(revision.started_by_name || revision.started_by || "")} · ${esc(revision.started_on || "")}</summary>
				<div class="qae-reevaluation-summary">
					<div><span>${__("Original AI Marks")}</span><b>${esc(revision.original_total_marks)} / ${esc(revision.maximum_total_marks)}</b></div>
					<div><span>${__("Total Deductions")}</span><b>${esc(revision.total_deductions || 0)}</b></div>
					<div><span>${__("Revised AI Marks")}</span><b>${esc(revision.revised_total_marks ?? "—")} / ${esc(revision.maximum_total_marks)}</b></div>
					<div><span>${__("Final Approved Marks")}</span><b>${revision.final_approved_marks == null ? "—" : `${esc(revision.final_approved_marks)} / ${esc(revision.final_approved_total_marks)}`}</b></div>
				</div>
				${revision.evaluator_instructions ? `<p><b>${__("Evaluator instructions")}:</b> ${esc(revision.evaluator_instructions)}</p>` : ""}
				<table class="qae-reevaluation-table"><thead><tr><th>${__("Question")}</th><th>${__("Original AI")}</th><th>${__("Reassessed AI")}</th><th>${__("Deduction")}</th><th>${__("Final")}</th><th>${__("Reason and rubric")}</th></tr></thead><tbody>${questionRows || `<tr><td colspan="6">${esc(revision.error || __("Question results will appear when processing finishes."))}</td></tr>`}</tbody></table>
				<div class="qae-reevaluation-actions">
					${ready ? `<button class="btn btn-default qae-save-reevaluation" data-revision="${esc(revision.revision_number)}">${__("Save Re-evaluation")}</button>` : ""}
					${saved ? `<button class="btn btn-primary qae-approve-reevaluation" data-revision="${esc(revision.revision_number)}">${__("Approve Final Marks")}</button>` : ""}
					${revision.final_approved_by_name ? `<span>${__("Approved by")} ${esc(revision.final_approved_by_name)} · ${esc(revision.final_approved_on || "")}</span>` : ""}
				</div>
			</details>`;
		}).join("");
		return `<section class="qae-reevaluation-panel"><div class="qae-reevaluation-heading"><h3>${__("AI Re-evaluation")}</h3><span class="qae-status qae-status-${esc(status.toLowerCase().replace(/\s+/g, "-"))}">${esc(status)}</span></div>
			${pending ? `<div class="qae-reevaluation-progress"><span class="spinner-border spinner-border-sm"></span> ${__("Re-evaluating questions")} · ${esc(review.reevaluation_progress || "0/0")}</div>` : ""}
			${review.reevaluation_error ? `<p class="text-danger">${esc(review.reevaluation_error)}</p>` : ""}${revisions || `<p class="qae-muted">${__("No re-evaluation revisions yet. Configure global or question-wise deduction rules to begin.")}</p>`}</section>`;
	}

	function renderReview() {
		const row = currentEmployee();
		const review = state.review;
		const questions = review?.details?.questions || [];
		const question = questions[state.questionIndex];
		const selectedPlan = plan();
		const isApproved = row?.status === "Approved";
		const hasEvaluation = ["Pending Review", "Approved", "Completed"].includes(row?.status);
		if (!row) {
			root.find(".qae-review-panel").html(`<div class="qae-empty-state"><span>✧</span><h2>${__("Select an assessment and employee")}</h2><p>${__("Choose a employee from the roster to review answer sheets and evaluation results.")}</p></div>`);
			return;
		}
		if (!review || !question) {
			root.find(".qae-review-panel").html(`<div class="qae-employee-summary">
				<div class="qae-employee-id">♙</div><div><h2>${esc(row.employee_name || row.employee)}</h2><span>${__("Employee ID")} ${esc(row.employee || row.employee)} · ${esc(selectedLabel(selectedPlan?.employee_group, "employee_groups"))} · ${esc(selectedLabel(selectedPlan?.department, "departments"))}</span></div>
				<div class="qae-summary-total"><b>${hasEvaluation ? `${esc(row.marks)} / ${esc(row.total_marks)}` : "—"}</b><span>${esc(row.status || __("Pending"))}</span></div>
				<div class="qae-summary-actions"><button class="btn btn-primary qae-evaluate-one" ${row.has_answer_sheet ? "" : "disabled"}>${__("Evaluate Employee")}</button>
					${row.answer_sheet ? `<a class="btn btn-default" href="${esc(row.answer_sheet)}" target="_blank" rel="noopener">${__("View Answer Sheet")}</a>` : `<span class="qae-muted">${__("Upload an answer sheet to begin.")}</span>`}</div>
			</div><div class="qae-empty-state qae-status-empty"><span>✧</span><h2>${esc(row.status || __("Not Started"))}</h2>
				<p>${row.error ? esc(row.error) : row.has_answer_sheet ? __("Evaluation details will appear here after AI processing finishes.") : __("Upload an answer sheet for this employee, then start the AI evaluation.")}</p></div>`);
			root.find(".qae-evaluate-one").on("click", () => runEvaluation(row.employee));
			return;
		}
		const referenceSource = question.reference_source || __("Official answers uploaded on the Drheal Assessment Plan");
		const questionsNav = questions.map((item, index) => {
			const flags = item.flags || [];
			const isIssue = item.teacher_review_required || flags.length > 0;
			return `<button class="qae-question-pill ${index === state.questionIndex ? "active" : ""} ${isIssue ? "needs-review" : "verified"}" data-index="${index}">
				<span>Q${esc(item.question_number)}</span><b>${esc(item.awarded_marks)} / ${esc(item.maximum_marks)}</b>${isIssue ? " !" : " ✓"}
			</button>`;
		}).join("");
		const matchingPages = new Set((question.page_references || []).map(Number));
		const pagePreviews = (review.preprocessed_pages || []).map(page => `
			<button class="qae-page-thumb ${matchingPages.has(Number(page.page_number)) ? "matches-answer" : ""}" data-page="${esc(page.page_number)}" data-src="${esc(page.file_url)}" aria-label="${__('Open page')} ${esc(page.page_number)}">
				<img src="${esc(page.file_url)}" alt="${__('Answer sheet page')} ${esc(page.page_number)}" loading="lazy">
				<span>${__('Page')} ${esc(page.page_number)} · ${esc(page.width)}×${esc(page.height)}</span>
			</button>`).join("");
		root.find(".qae-review-panel").html(`<div class="qae-employee-summary">
				<div class="qae-employee-id">♙</div><div><h2>${esc(review.employee_name || review.employee)}</h2><span>${__("Employee ID")} ${esc(row.employee || row.employee)} · ${esc(selectedLabel(selectedPlan?.employee_group, "employee_groups"))} · ${esc(selectedLabel(selectedPlan?.department, "departments"))}</span></div>
				<div class="qae-summary-total"><span>${__("Total Questions")}: <b>${questions.length}</b></span><span>${__("Maximum Marks")}: <b>${esc(review.total_marks)}</b></span><span>${__("Original AI Suggested")}: <b>${esc(review.marks)} / ${esc(review.total_marks)}</b></span>${review.final_approved_marks == null ? "" : `<span>${__("Final Approved")}: <b>${esc(review.final_approved_marks)} / ${esc(review.final_approved_total_marks)}</b></span>`}</div>
				<div class="qae-summary-actions">${hasEvaluation ? `<button class="btn btn-default qae-reevaluate" ${["Queued", "Processing"].includes(review.reevaluation_status) ? "disabled" : ""}>${__("Re-evaluate")}</button>` : ""}<button class="btn btn-default qae-print-employee-report">▤ ${__("Print Employee Report")}</button><button class="btn btn-primary qae-approve" ${isApproved ? "disabled" : ""}>${isApproved ? __("Approved") : "✓ " + __("Approve Evaluation")}</button></div>
			</div>
			${renderReevaluationPanel(review)}
			<details class="qae-page-section" ${state.pagesExpandedFor === review.name ? "open" : ""}>
				<summary>${__('View Original Answer Sheet Pages')} <small>${__('Highlighted pages correspond to this question')}</small></summary>
				${pagePreviews ? `<div class="qae-page-previews">${pagePreviews}</div>` : `<p class="qae-muted">${esc(review.preprocessing_status === "Queued" || review.preprocessing_status === "Processing" ? __('Preparing private page previews…') : review.preprocessing_error || __('Open this section to prepare PDF page previews.'))}</p>${review.preprocessing_status === "Queued" || review.preprocessing_status === "Processing" ? "" : `<button class="btn btn-default qae-retry-page-previews">${review.preprocessing_error ? __('Retry page preparation') : __('Prepare PDF pages')}</button>`}`}
			</details>
			<nav class="qae-question-nav">${questionsNav}</nav>
			<div class="qae-question-title"><div><h2>${__("Question")} ${esc(question.question_number)}</h2><span>${__("Maximum Marks")}: ${esc(question.maximum_marks)}</span></div>
				<p>${esc(question.question_text)}</p><div class="qae-question-controls">
					<button class="btn btn-default qae-prev" ${state.questionIndex === 0 ? "disabled" : ""}>‹ ${__("Previous")}</button>
					<button class="btn btn-default qae-next" ${state.questionIndex >= questions.length - 1 ? "disabled" : ""}>${__("Next")} ›</button>
				</div></div>
			<div class="qae-evidence-grid">
				<article class="qae-evidence-card"><h3>▤ ${__("Question (AI Extracted)")}</h3>
					<span class="qae-muted">${__("Read directly from the answer sheet")}</span>
					<div class="qae-paper-preview">${esc(question.question_text)}</div></article>
				<article class="qae-evidence-card"><h3>▧ ${__("AI Extracted Employee Answer")}</h3>
					${review.answer_sheet ? `<a href="${esc(review.answer_sheet)}" target="_blank" rel="noopener">${__("Open answer sheet")} ↗</a>` : `<span class="qae-muted">${__("No answer sheet")}</span>`}
					<small class="qae-page-reference">${__('Original PDF page')}: ${(question.page_references || []).map(esc).join(', ') || '—'} · ${__('Type')}: ${esc(question.answer_type || 'text')}</small>
					<div class="qae-answer-preview">${esc(question.employee_answer || __("No answer found"))}</div></article>
				<article class="qae-evidence-card qae-reference-card"><h3>✧ ${__("Official Uploaded Answer")}</h3>
					<p>${esc(question.reference_answer || __("No uploaded answer found for this question; evaluation requires teacher review."))}</p>
					<small>${esc(referenceSource)}</small></article>
				<article class="qae-evidence-card"><h3>▤ ${__("Supplemental Syllabus Evidence")}</h3>
					${(question.syllabus_sources || []).length ? question.syllabus_sources.map(source => `<div class="qae-syllabus-source"><small>${esc(source.chunk_id ? `Chunk ${source.chunk_id} · ` : '')}${esc(source.chapter || __('Syllabus'))}${source.topic ? ` · ${esc(source.topic)}` : ''}${source.page_number ? ` · ${__('Page')} ${esc(source.page_number)}` : ''}</small><p>${esc(source.content || '')}</p></div>`).join('') : `<p>${__('No supplemental syllabus evidence retrieved.')}</p>`}</article>
			</div>
			<div class="qae-stage-grid">
				<article><h3>▣ ${__("AI Mark Rationale")}</h3><b>${esc(question.primary_marks ?? question.awarded_marks)} / ${esc(question.maximum_marks)}</b><p>${esc(question.explanation || "")}</p>${(question.missing_points || []).length ? `<strong>${__('Points not credited')}</strong><ul>${question.missing_points.map(point => `<li>${esc(point)}</li>`).join('')}</ul>` : ''}<p><b>${__('AI feedback')}:</b> ${esc(question.ai_feedback || question.feedback || '')}</p></article>
				<article><h3>⬟ ${__("AI Verification 2 (Independent)")}</h3><b>${question.verification_marks == null ? __("Not run") : `${esc(question.verification_marks)} / ${esc(question.maximum_marks)}`}</b><p>${esc(question.verification_explanation || __("No independent verification details."))}</p></article>
				<article><h3>⟳ ${__("AI Re-evaluation (Final Recommendation)")}</h3><b>${esc(question.awarded_marks)} / ${esc(question.maximum_marks)}</b><p>${esc(question.reevaluation_explanation || question.feedback || "")}</p></article>
			</div>
			<div class="qae-teacher-grid">
				<section class="qae-criteria"><h3>${__("Evaluation Criteria (AI Recommendation)")}</h3>
					<div class="qae-criteria-score"><span>${esc(question.evaluation || __("Requires Teacher Review"))}</span><b>${question.confidence == null ? __('Not estimated') : `${Math.round(Number(question.confidence) * 100)}% ${__('grading confidence')}`}</b></div>
					<p>${__('Answer type')}: ${esc(question.answer_type || 'text')} · ${__('Handwriting confidence')}: ${question.handwriting_confidence == null ? __('Not estimated') : `${Math.round(Number(question.handwriting_confidence) * 100)}%`} · ${__('Page')}: ${(question.page_references || []).map(esc).join(', ') || '—'}</p>
					<p>${esc(question.explanation || "")}</p><div class="qae-flags">${(question.flags || []).map(flag => `<span>${esc(flag.replaceAll("_", " "))}</span>`).join("")}</div></section>
				<section class="qae-teacher-review"><h3>✎ ${__("Teacher Review (Editable)")}</h3>
					<label>${__("Final Marks")}<input class="qae-final-marks" type="number" min="0" max="${esc(question.maximum_marks)}" step="0.01" value="${esc(question.awarded_marks)}" ${isApproved ? "disabled" : ""}></label>
					<label>${__("Teacher Comments")}<textarea class="qae-teacher-comments" rows="3" ${isApproved ? "disabled" : ""}>${esc(question.teacher_feedback || "")}</textarea></label>
					<div class="qae-save-actions"><button class="btn btn-default qae-save" ${isApproved ? "disabled" : ""}>${__("Save Changes")}</button><button class="btn btn-primary qae-save-approve" ${isApproved ? "disabled" : ""}>${__("Save & Approve")}</button></div>
				</section>
			</div>
			<footer class="qae-review-footer"><button class="btn btn-default qae-prev-bottom" ${state.questionIndex === 0 ? "disabled" : ""}>‹ ${__("Previous Question")}</button>
				<strong>${__("Question")} ${state.questionIndex + 1} ${__("of")} ${questions.length}</strong>
				<button class="btn btn-default qae-next-bottom" ${state.questionIndex >= questions.length - 1 ? "disabled" : ""}>${__("Next Question")} ›</button></footer>`);
		root.find(".qae-question-pill").on("click", function () {
			captureCurrentQuestion();
			state.questionIndex = Number($(this).data("index"));
			renderReview();
		});
		root.find(".qae-page-thumb").on("click", function () {
			const src = $(this).data("src");
			const page = $(this).data("page");
			const viewer = new frappe.ui.Dialog({
				title: `${__('Answer Sheet Page')} ${page}`,
				size: "large",
				fields: [{fieldtype: "HTML", fieldname: "image"}],
			});
			viewer.$wrapper.addClass("qae-page-viewer");
			viewer.fields_dict.image.$wrapper.html(`<div class="qae-page-viewer-stage"><img src="${esc(src)}" alt="${__('Answer sheet page')} ${esc(page)}" class="qae-page-viewer-image"></div>`);
			viewer.fields_dict.image.$wrapper.on("click", ".qae-page-viewer-image", function () {
				$(this).toggleClass("zoomed");
				$(this).closest(".qae-page-viewer-stage").toggleClass("zoomed");
			});
			viewer.show();
		});
		root.find(".qae-retry-page-previews").on("click", () => startPagePreprocessing(review.name));
		root.find(".qae-page-section").on("toggle", function () {
			if (!this.open) {
				if (state.pagesExpandedFor === review.name) state.pagesExpandedFor = null;
				return;
			}
			state.pagesExpandedFor = review.name;
			if (review.preprocessed_pages?.length) return;
			if (["Queued", "Processing"].includes(review.preprocessing_status)) {
				state.previewProcessingFor = review.name;
				pollPagePreprocessing(review.name);
			} else {
				startPagePreprocessing(review.name);
			}
		});
		root.find(".qae-prev, .qae-prev-bottom").on("click", () => changeQuestion(-1));
		root.find(".qae-next, .qae-next-bottom").on("click", () => changeQuestion(1));
		root.find(".qae-save").on("click", () => saveReview(false));
		root.find(".qae-save-approve, .qae-approve").on("click", () =>
			frappe.confirm(__("Approve this evaluation using the teacher marks shown?"), () => saveReview(true))
		);
		root.find(".qae-print-employee-report").on("click", printEmployeeReport);
		root.find(".qae-reevaluate").on("click", () => {
			if (state.reviewDirty) {
				frappe.msgprint(__("Save the current question review before starting a re-evaluation."));
				return;
			}
			openReevaluationDialog(review);
		});
		root.find(".qae-save-reevaluation").on("click", function () {
			saveReevaluation(Number($(this).data("revision")), false);
		});
		root.find(".qae-approve-reevaluation").on("click", function () {
			const revision = Number($(this).data("revision"));
			frappe.confirm(__("Approve the revised marks for this evaluation?"), () => saveReevaluation(revision, true));
		});
		root.find(".qae-final-marks, .qae-teacher-comments").on("input", () => {
			state.reviewDirty = true;
			state.dirtyQuestions.add(state.questionIndex);
		});
	}

	function printEmployeeReport() {
		const row = currentEmployee();
		const review = state.review;
		const questions = review?.details?.questions || [];
		if (!row || !review || review.employee !== row.employee || !questions.length) {
			frappe.msgprint(__("Load a completed evaluation for this employee before printing the report."));
			return;
		}

		const reportWindow = window.open("", "_blank");
		if (!reportWindow) {
			frappe.msgprint(__("Allow pop-ups to print this employee's report."));
			return;
		}
		captureCurrentQuestion();

		const selectedPlan = plan();
		const maximumMarks = questions.reduce((sum, item) => sum + Number(item.maximum_marks || 0), 0);
		const aiMarks = questions.reduce((sum, item) => sum + Number(item.primary_marks ?? item.awarded_marks ?? 0), 0);
		const finalMarks = questions.reduce((sum, item) => sum + Number(item.awarded_marks || 0), 0);
		const percentage = maximumMarks ? (finalMarks / maximumMarks * 100).toFixed(1) : "0.0";
		const employeeName = review.employee_name || row.employee_name || row.employee;
		const questionSections = questions.map(item => {
			const max = Number(item.maximum_marks || 0);
			const final = Number(item.awarded_marks || 0);
			const reduced = Math.max(0, max - final);
			const rationale = item.explanation || item.reevaluation_explanation || item.feedback || __("No specific deduction reason was recorded.");
			const reasons = (item.missing_points || []).map(point => `<li>${esc(point)}</li>`).join("");
			const reductionReason = reduced > 0
				? `<p>${esc(rationale)}</p>${reasons ? `<b>${esc(__('Points not credited'))}:</b><ul>${reasons}</ul>` : ""}`
				: `<p>${esc(__("No marks were deducted for this answer."))}</p><p>${esc(rationale)}</p>`;
			return `<section class="question-card">
				<header class="question-head"><div><span class="question-number">${esc(__('Question'))} ${esc(item.question_number)}</span><p>${esc(item.question_text || "—")}</p></div><div class="score">${esc(final)} / ${esc(max)}<small>${esc(__('Final marks'))}</small></div></header>
				<div class="answer-grid"><article><h3>${esc(__('Employee answer'))}</h3><p>${esc(item.employee_answer || __('No answer extracted'))}</p></article><article><h3>${esc(__('Official answer'))}</h3><p>${esc(item.reference_answer || __('No official answer found'))}</p></article></div>
				<div class="mark-summary"><b>${esc(__('AI suggested'))}: ${esc(item.primary_marks ?? final)} / ${esc(max)}</b><b>${esc(__('Final awarded'))}: ${esc(final)} / ${esc(max)}</b><b>${esc(__('Marks not awarded'))}: ${esc(reduced)}</b></div>
				<div class="explanation"><h3>${esc(reduced > 0 ? __('Why marks were reduced') : __('AI evaluation rationale'))}</h3>${reductionReason}</div>
				${item.ai_feedback || item.feedback ? `<p><b>${esc(__('AI feedback'))}:</b> ${esc(item.ai_feedback || item.feedback)}</p>` : ""}
				<div class="verification"><b>${esc(__('Independent verification'))}:</b> ${item.verification_marks == null ? esc(__('Not run')) : `${esc(item.verification_marks)} / ${esc(max)}`} ${item.verification_explanation ? `· ${esc(item.verification_explanation)}` : ""}</div>
				${item.reevaluation_explanation ? `<div class="verification"><b>${esc(__('AI re-evaluation'))}:</b> ${esc(item.reevaluation_explanation)}</div>` : ""}
				<div class="meta-line">${esc(__('Evaluation confidence'))}: ${item.confidence == null ? esc(__('Not estimated')) : `${Math.round(Number(item.confidence) * 100)}%`} · ${esc(__('Handwriting confidence'))}: ${item.handwriting_confidence == null ? esc(__('Not estimated')) : `${Math.round(Number(item.handwriting_confidence) * 100)}%`} · ${esc(__('Answer sheet pages'))}: ${(item.page_references || []).map(esc).join(", ") || "—"}</div>
				${item.flags?.length ? `<div class="flags"><b>${esc(__('Review flags'))}:</b> ${item.flags.map(flag => esc(String(flag).replaceAll("_", " "))).join(" · ")}</div>` : ""}
				<div class="teacher-note"><b>${esc(__('Teacher comments'))}:</b><p>${esc(item.teacher_feedback || __('No teacher comment'))}</p></div>
			</section>`;
		}).join("");
		const className = selectedLabel(selectedPlan?.employee_group, "employee_groups");
		const department = selectedLabel(selectedPlan?.department, "departments");
		const generatedOn = new Date().toLocaleString();
		const reportHtml = `<!doctype html><html><head><meta charset="utf-8"><title>${esc(employeeName)} - ${esc(__('AI Exam Evaluation'))}</title>
			<style>
				@page{size:A4;margin:14mm}*{box-sizing:border-box}body{font:11px Arial,sans-serif;line-height:1.45;color:#25213a;margin:0}h1{font-size:21px;margin:0;color:#281850}h2{font-size:14px;margin:20px 0 8px;color:#281850}h3{font-size:11px;margin:0 0 5px;color:#51446d}.toolbar{margin:0 0 12px}.report-header{border-bottom:2px solid #6934bd;padding-bottom:10px}.subtitle{color:#665d76;margin:4px 0}.identity,.scores{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-top:12px}.identity div,.score-box{border:1px solid #ded8e9;border-radius:5px;padding:7px}.identity span,.score-box span{display:block;color:#716880;font-size:9px}.identity b,.score-box b{display:block;margin-top:2px;font-size:11px}.score-box{background:#f7f3ff}.scores{grid-template-columns:repeat(3,1fr)}.question-card{border:1px solid #dcd6e6;border-radius:6px;padding:10px;margin:11px 0;break-inside:avoid;page-break-inside:avoid}.question-head{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #e8e3ef;padding-bottom:7px}.question-head p{margin:4px 0 0;font-weight:600}.question-number{font-weight:700;color:#6125b0}.score{text-align:right;font-weight:700;white-space:nowrap;color:#321e5e}.score small{display:block;font-size:9px;font-weight:400;color:#706881}.answer-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:8px}.answer-grid article{border:1px solid #e9e4ee;border-radius:4px;padding:7px;min-width:0}.answer-grid p,.explanation p,.teacher-note p{white-space:pre-wrap;margin:3px 0}.mark-summary{display:flex;gap:14px;flex-wrap:wrap;background:#f6f2fc;padding:7px;margin-top:8px}.explanation{margin-top:8px}.explanation ul{margin:3px 0;padding-left:18px}.verification,.flags,.meta-line,.teacher-note{margin-top:7px;padding-top:6px;border-top:1px solid #eee9f2}.teacher-note{background:#fbf9ff;padding:7px}.foot{margin-top:18px;color:#777;font-size:9px}@media print{.toolbar{display:none}}
			</style></head><body><div class="toolbar"><button onclick="window.print()">${esc(__('Print / Save as PDF'))}</button></div>
			<header class="report-header"><h1>${esc(__('AI Exam Evaluation'))}</h1><p class="subtitle">${esc(__('Individual Employee Evaluation Report'))}</p>
			<div class="identity"><div><span>${esc(__('Employee'))}</span><b>${esc(employeeName)}</b></div><div><span>${esc(__('Employee ID'))}</span><b>${esc(row.employee || row.employee)}</b></div><div><span>${esc(__('Employee Group'))}</span><b>${esc(className || "—")}</b></div><div><span>${esc(__('Academic Year'))}</span><b>${esc(selectedPlan?.department || "—")}</b></div><div><span>${esc(__('Department'))}</span><b>${esc(department || "—")}</b></div><div><span>${esc(__('Drheal Assessment Plan'))}</span><b>${esc(selectedPlan?.assessment_name || selectedPlan?.name || "—")}</b></div><div><span>${esc(__('Evaluation Status'))}</span><b>${esc(review.status || row.status || "—")}</b></div><div><span>${esc(__('Drheal Assessment Result'))}</span><b>${esc(review.name || "—")}</b></div></div></header>
			<div class="scores"><div class="score-box"><span>${esc(__('AI suggested total'))}</span><b>${aiMarks} / ${maximumMarks}</b></div><div class="score-box"><span>${esc(__('Final awarded total'))}</span><b>${finalMarks} / ${maximumMarks}</b></div><div class="score-box"><span>${esc(__('Final percentage'))}</span><b>${percentage}%</b></div></div>
			<h2>${esc(__('Question-wise evaluation and marks rationale'))}</h2>${questionSections}
			<p class="foot">${esc(__('Generated'))}: ${esc(generatedOn)}${state.reviewDirty ? ` · ${esc(__('Includes unsaved teacher edits'))}` : ""}</p>
			<script>window.addEventListener("load",()=>setTimeout(()=>window.print(),300));</script></body></html>`;
		reportWindow.document.open();
		reportWindow.document.write(reportHtml);
		reportWindow.document.close();
	}

	function changeQuestion(delta) {
		captureCurrentQuestion();
		const count = state.review?.details?.questions?.length || 0;
		state.questionIndex = Math.max(0, Math.min(count - 1, state.questionIndex + delta));
		renderReview();
	}

	function captureCurrentQuestion() {
		const question = state.review?.details?.questions?.[state.questionIndex];
		if (!question || !state.dirtyQuestions.has(state.questionIndex)) return;
		question.awarded_marks = root.find(".qae-final-marks").val();
		question.teacher_feedback = root.find(".qae-teacher-comments").val();
	}

	function discardEditsThen(callback, onCancel) {
		if (!state.reviewDirty) {
			callback();
			return;
		}
		frappe.confirm(
			__("Discard unsaved teacher review edits?"),
			() => {
				state.reviewDirty = false;
				state.dirtyQuestions.clear();
				callback();
			},
			onCancel
		);
	}

	function render() {
		renderContext();
		renderRoster();
		renderReview();
	}

	function refreshData() {
		if (!state.filters.assessment_plan) return;
		call("dashboard_data", {filters: state.filters}, data => {
			state.data = data || {};
			renderContext();
		});
	}

	function refreshRoster(loadSelectedReview = true) {
		const selectedPlan = plan();
		if (!selectedPlan) {
			state.cohort = null;
			renderCohort();
			state.roster = [];
			state.selectedEmployee = null;
			state.review = null;
			render();
			return;
		}
		call("get_cohort_analysis", {assessment_plan: selectedPlan.name}, cohort => {
			state.cohort = cohort;
			renderCohort();
		});
		call("get_native_result_roster", {
			assessment_plan: selectedPlan.name,
			mode: selectedPlan.employee_group ? "Entire Employee Group" : "Assessment Roster",
		}, roster => {
			state.roster = roster || [];
			if (!state.roster.some(row => row.employee === state.selectedEmployee)) {
				state.selectedEmployee = state.roster[0]?.employee || null;
				state.review = null;
				state.reviewDirty = false;
				state.dirtyQuestions.clear();
			}
			const row = currentEmployee();
			render();
			if (loadSelectedReview && row?.assessment_result
				&& ["Pending Review", "Approved", "Completed"].includes(row.status)
				&& state.review?.name !== row.assessment_result) {
				loadReview(row);
			}
		});
	}

	function loadReview(row) {
		state.review = null;
		state.reviewDirty = false;
		state.dirtyQuestions.clear();
		renderReview();
		call("get_native_result_review", {assessment_result: row.assessment_result}, review => {
			if (state.selectedEmployee !== row.employee) return;
			state.review = review;
			state.questionIndex = 0;
			renderReview();
		});
	}

	function startPagePreprocessing(resultName) {
		if (state.previewProcessingFor === resultName) return;
		state.previewProcessingFor = resultName;
		if (state.review?.name === resultName) {
			state.review.preprocessing_status = "Queued";
			renderReview();
		}
		call("prepare_native_answer_sheet_pages", {assessment_result: resultName}, () => {
			pollPagePreprocessing(resultName);
		}, () => {
			state.previewProcessingFor = null;
			if (state.review?.name === resultName) {
				state.review.preprocessing_status = "Failed";
				state.review.preprocessing_error = __("Could not start PDF preview processing.");
				renderReview();
			}
		});
	}

	function pollPagePreprocessing(resultName) {
		setTimeout(() => {
			if (state.review?.name !== resultName) {
				state.previewProcessingFor = null;
				return;
			}
			call("get_native_result_review", {assessment_result: resultName}, review => {
				state.review = review;
				renderReview();
				if (["Queued", "Processing"].includes(review.preprocessing_status)) {
					pollPagePreprocessing(resultName);
				} else {
					state.previewProcessingFor = null;
				}
			});
		}, 2500);
	}

	function selectEmployee(employeeId) {
		if (state.selectedEmployee === employeeId) return;
		discardEditsThen(() => {
			state.selectedEmployee = employeeId;
			state.review = null;
			state.questionIndex = 0;
			renderRoster();
			const row = currentEmployee();
			if (row?.assessment_result && ["Pending Review", "Approved", "Completed"].includes(row.status)) {
				loadReview(row);
			} else {
				renderReview();
			}
		});
	}

	function saveReview(approve) {
		const row = currentEmployee();
		const question = state.review?.details?.questions?.[state.questionIndex];
		if (!row?.assessment_result || !question) return;
		captureCurrentQuestion();
		const changes = [...state.dirtyQuestions].map(index => {
			const item = state.review.details.questions[index];
			return {
				question_number: item.question_number,
				awarded_marks: item.awarded_marks,
				teacher_feedback: item.teacher_feedback,
			};
		});
		call("review_native_result", {
			assessment_result: row.assessment_result,
			question_changes: JSON.stringify(changes),
			approve: approve ? 1 : 0,
		}, () => {
			notify(approve ? __("Evaluation approved") : __("Question review saved"));
			state.review = null;
			state.reviewDirty = false;
			state.dirtyQuestions.clear();
			refreshRoster();
			refreshData();
		});
	}

	function openReevaluationDialog(review, batchMode = false) {
		const questions = review?.details?.questions || [];
		if (!questions.length || !review?.name) return;
		const previousRules = review.latest_reevaluation?.rules || {};
		const previousGlobal = previousRules.global_rules || {};
		const previousQuestions = previousRules.question_rules || {};
		const renderRuleRow = (kind, label, rule = {}, questionNumber = null) => {
			const isQuestion = questionNumber !== null;
			return `<tr class="qae-deduction-rule-row" data-mistake="${esc(kind)}" ${isQuestion ? `data-question="${esc(questionNumber)}"` : ""}>
				<td>${esc(label)}</td>${isQuestion ? `<td><input class="qae-deduction-override" type="checkbox" ${rule.override ? "checked" : ""} aria-label="${__("Override global rule")}"></td>` : ""}
				<td><input class="qae-deduction-enabled" type="checkbox" ${rule.enabled ? "checked" : ""} aria-label="${__("Enable deduction")}"></td>
				<td><input class="qae-deduction-marks" type="number" min="0" step="0.01" value="${esc(rule.deduction_marks ?? (isQuestion ? previousGlobal[kind]?.deduction_marks : 0) ?? 0)}"></td>
				<td><input class="qae-deduction-instructions" type="text" value="${esc(rule.instructions || "")}" placeholder="${__("Optional evaluator instructions")}"></td></tr>`;
		};
		const globalRows = reevaluationMistakes.map(([kind, label]) => renderRuleRow(kind, label, previousGlobal[kind] || {})).join("");
		const questionRows = questions.map(question => {
			const number = String(question.question_number);
			const prior = previousQuestions[number] || {};
			return `<details class="qae-question-rule"><summary>${__("Question")} ${esc(number)} · ${esc(question.maximum_marks)} ${__("marks")} · ${esc(question.question_text || "")}</summary>
				<div class="qae-rule-table-scroll"><table class="qae-deduction-rule-table"><thead><tr><th>${__("Mistake")}</th><th>${__("Override global")}</th><th>${__("Enabled")}</th><th>${__("Deduction marks")}</th><th>${__("Instructions")}</th></tr></thead>
				<tbody>${reevaluationMistakes.map(([kind, label]) => renderRuleRow(kind, label, prior[kind] || {}, number)).join("")}</tbody></table></div></details>`;
		}).join("");
		const dialog = new frappe.ui.Dialog({
			title: batchMode
				? `${__("Re-evaluate all completed employees")} · ${esc(plan()?.assessment_name || plan()?.name || "")}`
				: `${__("Re-evaluate")} · ${esc(review.employee_name || review.employee)}`,
			size: "extra-large",
			fields: [{fieldtype: "HTML", fieldname: "configuration"}],
			primary_action_label: batchMode ? __("Restart All AI Evaluations") : __("Restart AI Evaluation"),
			primary_action() {
				const host = dialog.fields_dict.configuration.$wrapper;
				const globalRules = {};
				const questionRules = {};
				host.find(".qae-deduction-rule-row").each(function () {
					const row = $(this);
					const kind = String(row.data("mistake"));
					const rule = {
						enabled: row.find(".qae-deduction-enabled").is(":checked"),
						deduction_marks: row.find(".qae-deduction-marks").val() || 0,
						instructions: row.find(".qae-deduction-instructions").val() || "",
					};
					const questionNumber = row.data("question");
					if (questionNumber !== undefined) {
						if (!row.find(".qae-deduction-override").is(":checked")) return;
						questionRules[String(questionNumber)] ||= {};
						questionRules[String(questionNumber)][kind] = {...rule, override: true};
					} else {
						globalRules[kind] = rule;
					}
				});
				const evaluatorInstructions = host.find(".qae-reevaluation-instructions").val() || "";
				const deductionRules = {global_rules: globalRules, question_rules: questionRules, evaluator_instructions: evaluatorInstructions};
				const primaryButton = dialog.get_primary_btn();
				primaryButton.prop("disabled", true);
				const method = batchMode ? "start_native_reevaluation_group" : "start_native_reevaluation";
				const args = batchMode ? {assessment_plan: plan()?.name} : {assessment_result: review.name};
				call(method, {
					...args,
					deduction_rules: JSON.stringify(deductionRules),
					evaluator_instructions: evaluatorInstructions,
				}, result => {
					dialog.hide();
					if (batchMode) {
						notify(__("Re-evaluation queued for {0} employee(s); {1} skipped.", [result.queued_count || 0, result.skipped?.length || 0]));
						refreshRoster(false);
						refreshData();
						return;
					}
					state.review.reevaluation_status = "Queued";
					state.review.reevaluation_progress = `0/${result.question_count || questions.length}`;
					notify(__("Re-evaluation queued"));
					renderReview();
					pollReevaluation(review.name);
				}, () => primaryButton.prop("disabled", false));
			},
		});
		dialog.fields_dict.configuration.$wrapper.html(`<div class="qae-reevaluation-config">
			<p>${batchMode
				? __("These rules will be applied to every completed employee evaluation in this plan. Question-wise overrides apply to the same question number across employees. Each employee gets a separate revision.")
				: __("Configure enabled deductions. Question-wise overrides replace the global rule for that mistake; a disabled override suppresses the global deduction for that question.")}</p>
			<h4>${__("Global deduction rules")}</h4>
			<div class="qae-rule-table-scroll"><table class="qae-deduction-rule-table"><thead><tr><th>${__("Mistake")}</th><th>${__("Enabled")}</th><th>${__("Deduction marks")}</th><th>${__("Evaluator instructions")}</th></tr></thead><tbody>${globalRows}</tbody></table></div>
			<details class="qae-question-rule-section"><summary>${__("Question-wise overrides")}</summary>${questionRows}</details>
			<label>${__("Additional evaluator instructions")}<textarea class="qae-reevaluation-instructions" rows="3">${esc(previousRules.evaluator_instructions || "")}</textarea></label>
		</div>`);
		dialog.show();
	}

	function pollReevaluation(resultName) {
		setTimeout(() => {
			if (state.review?.name !== resultName) return;
			call("get_native_result_review", {assessment_result: resultName}, review => {
				if (state.review?.name !== resultName) return;
				state.review = review;
				renderReview();
				if (["Queued", "Processing"].includes(review.reevaluation_status)) {
					pollReevaluation(resultName);
				} else if (review.reevaluation_status === "Ready to Save") {
					notify(__("AI re-evaluation is ready to save"));
				} else if (review.reevaluation_status === "Failed") {
					notify(review.reevaluation_error || __("AI re-evaluation failed"), "red");
				}
			});
		}, 4000);
	}

	function saveReevaluation(revisionNumber, approve) {
		const row = currentEmployee();
		if (!row?.assessment_result || !revisionNumber) return;
		call(approve ? "approve_native_reevaluation" : "save_native_reevaluation", {
			assessment_result: row.assessment_result,
			revision_number: revisionNumber,
		}, () => {
			notify(approve ? __("Final re-evaluation marks approved") : __("Re-evaluation saved"));
			loadReview(row);
			refreshRoster(false);
			refreshData();
		});
	}

	function runEvaluation(employeeId) {
		const selectedPlan = plan();
		if (!selectedPlan) return;
		if (!selectedPlan.custom_reference_answer_file) {
			frappe.msgprint(__("Upload the official answers on the selected Drheal Assessment Plan before starting evaluation."));
			return;
		}
		call("generate_native_evaluation", {
			assessment_plan: selectedPlan.name,
			mode: employeeId
				? "Individual Employee"
				: selectedPlan.employee_group ? "Entire Employee Group" : "Assessment Roster",
			employee: employeeId || null,
		}, result => {
			notify(__("{0} evaluation(s) queued.", [result.queued?.length || 0]));
			refreshRoster();
		});
	}

	function uploadFiles(files, employeeId) {
		if (!employeeId) {
			root.find(".qae-upload-result").text(__("Choose a employee first."));
			return;
		}
		call("upload_answer_sheets", {
			assessment_plan: state.filters.assessment_plan,
			employee: employeeId,
			file_urls: files.map(file => file.file_url),
		}, result => {
			const message = __("{0} files saved as a {1}-page answer sheet on Drheal Assessment Result {2}.", [
				result.source_file_count, result.page_count, result.assessment_result,
			]);
			root.find(".qae-upload-result").text(message);
			notify(__("Answer sheets uploaded"));
			refreshRoster();
		});
	}

	function openUploader(isZip) {
		const selectedPlan = plan();
		if (!selectedPlan) {
			frappe.msgprint(__("Select an Drheal Assessment Plan first."));
			return;
		}
		if (!isZip && !state.selectedEmployee) {
			frappe.msgprint(__("Select a employee from the roster before uploading an answer sheet."));
			return;
		}
		if (!frappe.ui.FileUploader) {
			frappe.msgprint(__("The file uploader is unavailable. Refresh the page and try again."));
			return;
		}
		let uploader;
		const uploadedFiles = [];
		const employeeId = state.selectedEmployee;
		uploader = new frappe.ui.FileUploader({
			dialog_title: isZip ? __("Bulk Upload Answer Sheets (ZIP)") : __("Upload Multiple Answer Sheets"),
			allow_multiple: !isZip,
			allow_toggle_private: false,
			make_attachments_public: false,
			upload_notes: isZip ? "" : __("Select all files for this employee's answer sheet. They will be combined in selection order and replace the current answer sheet."),
			restrictions: {allowed_file_types: isZip ? [".zip"] : [".pdf", ".png", ".jpg", ".jpeg"]},
			on_success(file) {
				if (!isZip) {
					uploadedFiles.push(file);
					if (uploadedFiles.length === uploader.uploader.files.length) {
						uploader.dialog && uploader.dialog.hide();
						uploadFiles(uploadedFiles, employeeId);
					}
					return;
				}
				call("bulk_upload_answer_sheets", {
					assessment_plan: selectedPlan.name,
					file_url: file.file_url,
				}, result => {
					const skipped = result.skipped || [];
					const summary = __("{0} uploaded; {1} skipped.", [result.uploaded?.length || 0, skipped.length]);
					root.find(".qae-upload-result").text(
						summary + (skipped.length ? ` ${skipped.slice(0, 5).map(item => `${item.file}: ${item.reason}`).join(" · ")}` : "")
					);
					refreshRoster();
				});
			},
		});
	}

	function bindContext() {
		root.find(".qae-refresh-data").on("click", () => discardEditsThen(() => {
			state.review = null;
			refreshRoster(true);
			refreshData();
		}));
		root.find(".qae-filter-plan").on("change", function () {
			const selected = (state.options.assessment_plans || []).find(item => item.name === $(this).val());
			discardEditsThen(() => {
				if (selected) { state.filters.assessment_plan = selected.name; state.filters.employee_group = selected.employee_group || ""; }
				else delete state.filters.assessment_plan;
				state.selectedEmployee = null; state.review = null; refreshData(); refreshRoster();
			}, renderContext);
		});
		root.find(".qae-filter-group").on("change", function () {
			const value = $(this).val();
			discardEditsThen(() => {
				if (value) state.filters.employee_group = value; else delete state.filters.employee_group;
				const matches = planOptions();
				if (!matches.some(item => item.name === state.filters.assessment_plan)) { if (matches[0]) state.filters.assessment_plan = matches[0].name; else delete state.filters.assessment_plan; state.selectedEmployee = null; state.review = null; }
				refreshData(); refreshRoster();
			}, renderContext);
		});
	}

	function start() {
		call("get_filter_options", {}, options => {
			state.options = options || {};
			state.filters.assessment_plan = state.options.assessment_plans?.[0]?.name;
			const selectedPlan = plan();
			if (selectedPlan) {
				state.filters.employee_group = selectedPlan.employee_group || "";
			}
			call("dashboard_data", {filters: state.filters}, data => {
				state.data = data || {};
				render();
				refreshRoster();
			});
		});
	}

	const priorRefresh = $(wrapper).data("qae-refresh-interval");
	if (priorRefresh) clearInterval(priorRefresh);
	$(wrapper).data("qae-refresh-interval", setInterval(() => {
		if (!frappe.get_route().includes("ai-exam-evaluation")) return;
		if (state.reviewDirty) return;
		const active = document.activeElement;
		const editing = active && root[0].contains(active) && ["INPUT", "TEXTAREA"].includes(active.tagName);
		if (editing) return;
		refreshRoster();
		refreshData();
	}, 12000));
	frappe.require("/assets/drheal_ai_exam_evaluation/css/ai_exam_evaluation.css", start);
};
