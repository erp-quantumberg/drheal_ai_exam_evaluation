frappe.pages["drheal-question-paper-generator"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("AI Question Paper Generator"), single_column: true });
	page.main.addClass("qpg-page-main");
	page.main.html(`<div class="qpg-page">
		<header class="qpg-header"><div class="qpg-brand"><span class="qpg-sparkle">✦</span><div><h1>${__("AI Question Paper Generator")}</h1><p>${__("Create employee assessment papers from your syllabus and review or download each set.")}</p></div></div>
			<button class="btn btn-default qpg-help">ⓘ ${__("How it works")}</button></header>
		<nav class="qpg-steps"><span class="active"><b>1</b><strong>${__("Upload Syllabus")}</strong><small>${__("Add a source document")}</small></span><i></i><span><b>2</b><strong>${__("Configure Papers")}</strong><small>${__("Choose marks and format")}</small></span><i></i><span><b>3</b><strong>${__("Generate Sets")}</strong><small>${__("Create varied papers")}</small></span><i></i><span><b>4</b><strong>${__("Review & Download")}</strong><small>${__("Use a paper on a plan")}</small></span></nav>
		<div class="qpg-grid"><div class="qpg-left-column"><section class="qpg-card qpg-upload-card"><h2>⇧ ${__("Upload Syllabus")}</h2><button class="qpg-dropzone"><span>☁</span><b>${__("Drag & drop or choose a syllabus")}</b><small>${__("PDF, DOCX or TXT · searchable documents")}</small></button><div class="qpg-file"></div></section>
			<section class="qpg-card qpg-topics-card"><div class="qpg-topics-heading"><h2>✦ ${__("Extracted Topics (AI)")}</h2><span class="qpg-topic-count"></span></div><div class="qpg-topics"></div></section></div>
		<section class="qpg-card qpg-config-card"><h2>⚙ ${__("Question Paper Configuration")}</h2><div class="qpg-controls"></div><div class="qpg-distribution"><div class="qpg-section-title"><h3>✧ ${__("Marks Distribution")}</h3><span class="qpg-question-total"></span></div><p class="qpg-mark-hint">${__("Changing question counts adjusts marks each to match the selected Assessment Plan total. You can edit marks each afterward.")}</p><div class="qpg-type-rows"></div><div class="qpg-distribution-summary"><span>${__("Total Questions")}: <b class="qpg-question-count"></b></span><strong>${__("Total Marks")}: <b class="qpg-marks-total"></b> / <b class="qpg-target-marks"></b></strong></div></div>
			<div class="qpg-difficulty"><div class="qpg-section-title"><h3>◒ ${__("Difficulty Distribution")}</h3><span class="qpg-difficulty-total"></span></div><div class="qpg-difficulty-bar"><i></i><i></i><i></i></div><div class="qpg-difficulty-inputs"></div><label class="qpg-all-difficulty">${__("Difficulty for this paper")}<select class="qpg-all-difficulty-select"><option value="">${__("Use percentage mix")}</option><option value="Easy">${__("Easy")}</option><option value="Medium">${__("Medium")}</option><option value="Hard">${__("Hard")}</option></select></label></div>
			<button class="btn btn-primary qpg-generate">✦ ${__("Generate Question Papers")}</button><div class="qpg-feedback" aria-live="polite"></div></section>
			<aside class="qpg-side"><section class="qpg-card qpg-preview-card"><h2>▤ ${__("Generation Preview")}</h2><div class="qpg-preview"></div></section><section class="qpg-card qpg-recent-card"><div class="qpg-recent-heading"><h2>▤ ${__("Recent Question Papers")}</h2><button class="btn btn-link qpg-refresh">${__("Refresh")}</button></div><div class="qpg-recent"></div></section></aside>
		</div>
	</div>`);
	const root = page.main.find(".qpg-page");
	const typeRows = [
		{ name: "MCQ", label: __("Multiple Choice (MCQ)"), count: 10, marks: 1 },
		{ name: "Short answer", label: __("Short Answer (SA)"), count: 5, marks: 2 },
		{ name: "Long answer", label: __("Long Answer (LA)"), count: 4, marks: 5 },
		{ name: "Numerical", label: __("Numerical / Application"), count: 2, marks: 5 },
		{ name: "Fill in the blanks", label: __("Fill in the Blanks"), count: 0, marks: 1 },
	];
	const state = {
		data: { employee_groups: [], assessment_plans: [], recent_papers: [] },
		employeeGroup: "", assessmentPlan: "", syllabuses: [], syllabusTopics: {}, topics: [], topicStatus: "empty",
		paperCount: 5, duration: 120, typeCounts: Object.fromEntries(typeRows.map(item => [item.name, item.count])),
		typeMarks: Object.fromEntries(typeRows.map(item => [item.name, item.marks])),
		difficulty: { easy: 40, medium: 40, hard: 20 }, selectedDifficulty: "", polling: false,
	};
	const esc = value => frappe.utils.escape_html(value == null ? "" : String(value));
	const api = (method, args = {}) => frappe.call({ method: `drheal_ai_exam_evaluation.services.exam_evaluation.api.${method}`, args });
	const selectedPlan = () => state.data.assessment_plans.find(item => item.name === state.assessmentPlan);
	const plansForGroup = () => state.data.assessment_plans.filter(item => !state.employeeGroup || item.employee_group === state.employeeGroup);
	const questionCount = () => Object.values(state.typeCounts).reduce((sum, value) => sum + Math.max(0, Number(value) || 0), 0);
	const activeTypes = () => Object.entries(state.typeCounts).filter(([, count]) => Number(count) > 0).map(([name]) => name);
	const distributionTotal = () => Object.entries(state.typeCounts).reduce((sum, [name, count]) => sum + Number(count || 0) * Number(state.typeMarks[name] || 0), 0);
	function scaleMarksToPlan() {
		const plan = selectedPlan();
		const target = Number(plan?.maximum_assessment_score || 0);
		const activeRows = typeRows.filter(row => Number(state.typeCounts[row.name]) > 0);
		if (!activeRows.length || target <= 0) return;
		let currentTotal = distributionTotal();
		if (currentTotal <= 0) {
			for (const row of activeRows) state.typeMarks[row.name] = row.marks;
			currentTotal = distributionTotal();
		}
		if (currentTotal <= 0) return;
		const factor = target / currentTotal;
		for (const row of activeRows) {
			state.typeMarks[row.name] = Math.round(Number(state.typeMarks[row.name]) * factor * 100) / 100;
		}

		let remainder = Math.round((target - distributionTotal()) * 100);
		if (!remainder) return;
		for (const row of activeRows) {
			const count = Number(state.typeCounts[row.name]);
			const currentCents = Math.round(Number(state.typeMarks[row.name]) * 100);
			if (remainder % count === 0 && currentCents + remainder / count > 0) {
				state.typeMarks[row.name] = (currentCents + remainder / count) / 100;
				return;
			}
		}
		for (let first = 0; first < activeRows.length; first++) {
			const firstRow = activeRows[first];
			const firstCount = Number(state.typeCounts[firstRow.name]);
			const limit = Math.max(...activeRows.map(row => Number(state.typeCounts[row.name]))) + 1;
			for (let firstAdjustment = -limit; firstAdjustment <= limit; firstAdjustment++) {
				const remaining = remainder - firstCount * firstAdjustment;
				for (let second = first + 1; second < activeRows.length; second++) {
					const secondRow = activeRows[second];
					const secondCount = Number(state.typeCounts[secondRow.name]);
					if (remaining % secondCount !== 0) continue;
					const firstCents = Math.round(Number(state.typeMarks[firstRow.name]) * 100);
					const secondCents = Math.round(Number(state.typeMarks[secondRow.name]) * 100);
					const secondAdjustment = remaining / secondCount;
					if (firstCents + firstAdjustment <= 0 || secondCents + secondAdjustment <= 0) continue;
					state.typeMarks[firstRow.name] = (firstCents + firstAdjustment) / 100;
					state.typeMarks[secondRow.name] = (secondCents + secondAdjustment) / 100;
					return;
				}
			}
		}
	}

	function syncMarksInputs() {
		root.find('.qpg-type-row input[data-role="marks"]').each(function () {
			$(this).val(state.typeMarks[$(this).data("type")]);
		});
	}

	function renderFile() {
		root.find(".qpg-file").html(state.syllabuses.map(file => `<div class="qpg-file-row"><span class="qpg-pdf-icon">▣</span><div><b>${esc(file.file_name || file.name)}</b><small>${__("Syllabus ready")}</small></div><span class="qpg-ready">✓</span><button class="btn btn-link qpg-remove-file" data-file-url="${esc(file.file_url)}" aria-label="${__("Remove syllabus")}">×</button></div>`).join(""));
		root.find(".qpg-remove-file").on("click", function () {
			const fileUrl = $(this).data("file-url");
			state.syllabuses = state.syllabuses.filter(file => file.file_url !== fileUrl);
			delete state.syllabusTopics[fileUrl];
			state.topics = Object.values(state.syllabusTopics).flat();
			state.topicStatus = state.syllabuses.length ? "ready" : "empty";
			renderFile(); renderTopics(); renderPreview();
		});
	}

	function renderTopics() {
		const topics = state.topics || [];
		root.find(".qpg-topic-count").text(topics.length ? __("{0} Topics", [topics.length]) : "");
		if (state.topicStatus === "loading") {
			root.find(".qpg-topics").html(`<p class="qpg-topic-message">${__("Reading syllabus and extracting topics…")}</p>`);
		} else if (state.topicStatus === "failed") {
			root.find(".qpg-topics").html(`<p class="qpg-topic-message qpg-topic-error">${__("Topic extraction failed. You can still generate papers from the uploaded syllabus.")}</p>`);
		} else if (!topics.length) {
			root.find(".qpg-topics").html(`<p class="qpg-topic-message">${__("Upload a syllabus to see its topics here.")}</p>`);
		} else {
			root.find(".qpg-topics").html(topics.map((topic, index) => `<details class="qpg-topic"><summary><span>▣</span>${esc(topic.chapter)}</summary><p>${esc(topic.summary || "")}</p></details>`).join(""));
		}
	}

	function renderControls() {
		const plans = plansForGroup();
		if (!plans.some(item => item.name === state.assessmentPlan)) state.assessmentPlan = plans[0]?.name || "";
		const plan = selectedPlan();
		const currentPaper = plan?.current_model_paper;
		const currentPaperUrl = currentPaper?.generated_file || plan?.custom_generated_model_paper || plan?.custom_question_paper;
		const currentPaperTitle = currentPaperUrl?.split("/").pop() || currentPaper?.paper_title || currentPaper?.name || "";
		const usedPaperHtml = currentPaperUrl
			? `<div class="qpg-plan-used-paper"><b>${__("Currently used question paper")}</b><span class="qpg-plan-used-paper-name">${esc(currentPaperTitle)}</span><a href="${esc(currentPaperUrl)}" target="_blank" rel="noopener">${__("Open paper")} ↗</a></div>`
			: `<div class="qpg-plan-used-paper qpg-plan-used-paper-empty">${plan ? __("No generated question paper is currently used on this Assessment Plan.") : __("Select an Assessment Plan to see its currently used paper.")}</div>`;
		root.find(".qpg-controls").html(`<div class="qpg-form-row qpg-two"><label>${__("Employee Group")} <em>*</em><select class="qpg-group"><option value="">${__("Select Employee Group")}</option>${state.data.employee_groups.map(item => `<option value="${esc(item.name)}" ${item.name === state.employeeGroup ? "selected" : ""}>${esc(item.employee_group_name || item.name)}</option>`).join("")}</select></label>
			<label>${__("Assessment Plan")} <em>*</em><select class="qpg-plan"><option value="">${__("Select Assessment Plan")}</option>${plans.map(item => `<option value="${esc(item.name)}" ${item.name === state.assessmentPlan ? "selected" : ""}>${esc(item.assessment_name || item.name)}</option>`).join("")}</select></label></div>
			${usedPaperHtml}<div class="qpg-form-row qpg-three"><label>${__("Total Marks")}<input class="qpg-marks" readonly value="${esc(plan?.maximum_assessment_score || 0)}"></label>
			<label>${__("Duration (minutes)")}<input class="qpg-duration" type="number" min="1" max="480" value="${esc(state.duration)}"></label>
			<label>${__("Number of Papers")}<input class="qpg-paper-count" type="number" min="1" max="10" value="${esc(state.paperCount)}"></label></div>`);
		root.find(".qpg-group").on("change", function () {
			state.employeeGroup = $(this).val();
			state.assessmentPlan = plansForGroup()[0]?.name || "";
			scaleMarksToPlan();
			renderControls(); syncMarksInputs(); updateTypeTotals(); renderPreview(); refreshRecent();
		});
		root.find(".qpg-plan").on("change", function () {
			state.assessmentPlan = $(this).val();
			const plan = selectedPlan();
			if (plan) state.employeeGroup = plan.employee_group;
			scaleMarksToPlan();
			renderControls(); syncMarksInputs(); updateTypeTotals(); renderPreview(); refreshRecent();
		});
		root.find(".qpg-duration").on("input change", function () { state.duration = Number($(this).val()); renderPreview(); });
		root.find(".qpg-paper-count").on("input change", function () { state.paperCount = Number($(this).val()); renderPreview(); });
	}

	function renderTypes() {
		root.find(".qpg-type-rows").html(`<div class="qpg-type-head"><span>${__("Question Type")}</span><span>${__("No. of Questions")}</span><span>${__("Marks Each")}</span><span>${__("Total Marks")}</span></div>${typeRows.map((item, index) => `<div class="qpg-type-row"><span><i class="qpg-type-dot qpg-dot-${index}"></i>${esc(item.label)}</span><input type="number" min="0" max="50" data-role="count" data-type="${esc(item.name)}" value="${esc(state.typeCounts[item.name])}"><input type="number" min="0.01" step="0.01" data-role="marks" data-type="${esc(item.name)}" value="${esc(state.typeMarks[item.name])}"><b class="qpg-row-total" data-total-type="${esc(item.name)}"></b></div>`).join("")}`);
		root.find(".qpg-type-row input").on("input", function () {
			const type = $(this).data("type");
			if ($(this).data("role") === "count") state.typeCounts[type] = Math.max(0, Math.floor(Number($(this).val()) || 0));
			else state.typeMarks[type] = Math.max(0, Number($(this).val()) || 0);
			updateTypeTotals(); renderPreview();
		});
		root.find('.qpg-type-row input[data-role="count"]').on("change", function () {
			const type = $(this).data("type");
			state.typeCounts[type] = Math.max(0, Math.floor(Number($(this).val()) || 0));
			$(this).val(state.typeCounts[type]);
			scaleMarksToPlan();
			syncMarksInputs();
			updateTypeTotals(); renderPreview();
		});
		updateTypeTotals();
	}

	function updateTypeTotals() {
		root.find(".qpg-type-row").each(function () {
			const type = $(this).find('[data-role="count"]').data("type");
			$(this).find(".qpg-row-total").text((Number(state.typeCounts[type] || 0) * Number(state.typeMarks[type] || 0)).toFixed(2).replace(/\.00$/, ""));
		});
		const count = questionCount();
		root.find(".qpg-question-total, .qpg-question-count").text(__n("{0} question", "{0} questions", count, [count]));
		root.find(".qpg-marks-total").text(distributionTotal().toFixed(2).replace(/\.00$/, ""));
		root.find(".qpg-target-marks").text(Number(selectedPlan()?.maximum_assessment_score || 0));
	}

	function renderDifficulty() {
		const total = Object.values(state.difficulty).reduce((sum, value) => sum + (Number(value) || 0), 0);
		root.find(".qpg-difficulty-total").toggleClass("invalid", total !== 100).text(`${__("Total")}: ${total}%`);
		root.find(".qpg-difficulty-bar i").each(function (index) { const level = ["easy", "medium", "hard"][index]; $(this).css("flex", Math.max(0, Number(state.difficulty[level]) || 0)); });
		root.find(".qpg-difficulty-inputs").html(Object.entries(state.difficulty).map(([name, value]) => `<label class="qpg-difficulty-${name}"><span>${__(name[0].toUpperCase() + name.slice(1))}</span><input type="number" min="0" max="100" data-level="${name}" value="${esc(value)}"><b>%</b></label>`).join(""));
		root.find(".qpg-difficulty-inputs input").on("input change", function () { state.difficulty[$(this).data("level")] = Number($(this).val()) || 0; renderDifficulty(); renderPreview(); });
		root.find(".qpg-all-difficulty-select").val(state.selectedDifficulty);
		root.find(".qpg-all-difficulty-select").on("change", function () {
			const level = $(this).val();
			state.selectedDifficulty = level;
			renderPreview();
		});
	}

	function renderPreview() {
		const plan = selectedPlan();
		const marks = Number(plan?.maximum_assessment_score || 0);
		const marksConfigured = distributionTotal();
		const totalDifficulty = Object.values(state.difficulty).reduce((sum, value) => sum + (Number(value) || 0), 0);
		const count = questionCount();
		const questionCountValid = count >= 1 && count <= 50;
		const activeMarksValid = Object.entries(state.typeCounts).every(([type, value]) =>
			Number(value) <= 0 || Number(state.typeMarks[type]) > 0
		);
		const durationValid = Number(state.duration) >= 1 && Number(state.duration) <= 480;
		const paperCountValid = Number(state.paperCount) >= 1 && Number(state.paperCount) <= 10;
		const questionCountLabel = count > 50
			? __("Maximum 50 questions per paper")
			: count ? __("{0} questions per paper", [count]) : __("Set at least one question");
		const marksValid = activeMarksValid && Math.abs(marksConfigured - marks) <= 0.010001;
		root.find(".qpg-preview").html(`<p>${__("You are about to generate:")}</p><div class="qpg-preview-number"><strong>${esc(state.paperCount || 0)}</strong><b>${__("Question Papers")}</b></div>
			<ul><li class="${state.syllabuses.length ? "ok" : "pending"}">${state.syllabuses.length ? "✓" : "○"} ${state.syllabuses.length ? __("{0} syllabus files uploaded", [state.syllabuses.length]) : __("Upload a syllabus")}</li>
			${state.topics.length ? `<li class="ok">✓ ${__("Based on {0} syllabus topics", [state.topics.length])}</li>` : ""}
			<li class="${plan ? "ok" : "pending"}">${plan ? "✓" : "○"} ${plan ? esc(plan.employee_group) : __("Select an Employee Group and Assessment Plan")}</li>
			<li class="${marksValid ? "ok" : "pending"}">${marksValid ? "✓" : "○"} ${__("Marks distribution")}: ${esc(marksConfigured)} / ${esc(marks)}${activeMarksValid ? "" : ` · ${__("Set positive marks for each selected type")}`}</li>
			<li class="${questionCountValid ? "ok" : "pending"}">${questionCountValid ? "✓" : "○"} ${esc(questionCountLabel)}</li>
			<li class="${totalDifficulty === 100 ? "ok" : "pending"}">${totalDifficulty === 100 ? "✓" : "○"} ${__("Difficulty mix")}: ${esc(state.difficulty.easy)}% / ${esc(state.difficulty.medium)}% / ${esc(state.difficulty.hard)}%${state.selectedDifficulty ? ` · ${__("All questions")}: ${esc(__(state.selectedDifficulty))}` : ""}</li></ul>`);
		const ready = Boolean(plan && state.syllabuses.length && questionCountValid && activeMarksValid && durationValid && paperCountValid && Math.abs(marksConfigured - marks) <= 0.010001 && totalDifficulty === 100);
		root.find(".qpg-generate").prop("disabled", !ready).text(`✦ ${__("Generate {0} Question Papers", [state.paperCount || 0])}`);
	}

	function renderRecent() {
		const rows = state.data.recent_papers || [];
		const activePlan = selectedPlan();
		root.find(".qpg-recent").html(rows.length ? rows.map(item => `<article class="qpg-paper-row"><span class="qpg-paper-icon">▤</span><div class="qpg-paper-info"><b>${esc(item.paper_title || item.name)}</b><small>${esc(item.total_marks)} ${__("Marks")} · ${esc(item.question_count)} ${__("Questions")}</small><small>${__("Employee Group")}: ${esc(item.employee_group)}</small><small>${__("Assessment Plan")}: ${esc(item.assessment_plan)}</small>${item.name === activePlan?.current_model_paper?.name ? `<small class="qpg-applied-label">✓ ${__("Currently applied to this plan")}</small>` : ""}<small class="qpg-status qpg-status-${esc(String(item.status || "queued").toLowerCase())}">${esc(item.status)}</small></div><div class="qpg-paper-actions">${item.status === "Completed" ? `<a class="btn btn-default" href="${esc(item.generated_file)}" title="${__("Question Paper PDF")}" target="_blank" rel="noopener">↓</a>${item.answer_file ? `<a class="btn btn-default" href="${esc(item.answer_file)}" title="${__("Model Answer Key PDF")}" target="_blank" rel="noopener">${__("Key")}</a>` : ""}<button class="btn btn-default qpg-review" data-name="${esc(item.name)}">${__("Review")}</button><button class="btn btn-default qpg-use" data-name="${esc(item.name)}">${__("Use")}</button>` : item.status === "Failed" ? `<button class="btn btn-default qpg-retry" data-name="${esc(item.name)}">${__("Retry")}</button><button class="btn btn-default qpg-review" data-name="${esc(item.name)}">${__("Details")}</button>` : `<span class="qpg-wait">${__("Working…")}</span>`}</div></article>`).join("") : `<div class="qpg-empty">${__("Your generated papers will appear here.")}</div>`);
		root.find(".qpg-review").on("click", function () { reviewPaper($(this).data("name")); });
		root.find(".qpg-use").on("click", function () { usePaper($(this).data("name")); });
		root.find(".qpg-retry").on("click", function () { retryModelPaper($(this).data("name")); });
	}

	function retryModelPaper(name) {
		api("retry_model_paper_generation", { paper_name: name }).then(r => {
			if (r.message?.status === "queued") {
				frappe.show_alert({ message: __("Retry queued. Status will update here."), indicator: "blue" });
				refreshRecent();
			}
		}).catch(error => frappe.msgprint(error?.message || __("Could not retry this paper.")));
	}

	function refreshRecent() {
		return api("get_model_paper_generator_data", { employee_group: state.employeeGroup, assessment_plan: state.assessmentPlan }).then(r => {
			if (r.message) {
				state.data.recent_papers = r.message.recent_papers || [];
				state.data.assessment_plans = r.message.assessment_plans || state.data.assessment_plans;
				renderControls(); renderRecent(); renderPreview(); pollIfNeeded();
			}
		});
	}

	function pollIfNeeded() {
		if (state.polling || !(state.data.recent_papers || []).some(item => ["Queued", "Processing"].includes(item.status))) return;
		state.polling = true;
		setTimeout(() => refreshRecent().finally(() => { state.polling = false; }), 5000);
	}

	function reviewPaper(name) {
		api("get_model_paper", { paper_name: name }).then(r => {
			const paper = r.message;
			if (!paper) return;
			const questionHtml = (paper.questions || []).map(q => `<div class="qpg-review-question"><b>${__("Question")} ${esc(q.question_number)} · ${esc(q.question_type)} · ${esc(q.maximum_marks)} ${__("marks")}</b><p>${esc(q.question_text)}</p></div>`).join("");
			const downloadLink = paper.status === "Completed" ? `<p>${paper.generated_file ? `<a class="btn btn-primary" href="${esc(paper.generated_file)}" target="_blank" rel="noopener">${__("Download Question Paper PDF")}</a>` : ""} ${paper.answer_file ? `<a class="btn btn-default" href="${esc(paper.answer_file)}" target="_blank" rel="noopener">${__("Download Model Answer Key PDF")}</a>` : ""}</p>` : "";
			const dialog = new frappe.ui.Dialog({ title: paper.paper_title, size: "large", fields: [{ fieldtype: "HTML", fieldname: "preview" }] });
			dialog.fields_dict.preview.$wrapper.html(`<p>${esc(paper.employee_group)} · ${esc(paper.total_marks)} ${__("marks")} · ${esc(paper.duration_minutes)} ${__("minutes")}</p>${paper.error ? `<div class="alert alert-danger">${esc(paper.error)}</div>` : questionHtml}${downloadLink}`);
			dialog.show();
		});
	}

	function usePaper(name) {
		api("use_model_paper_for_plan", { paper_name: name }).then(r => {
			if (r.message?.status === "applied") {
				frappe.show_alert({ message: __("{0} is now used on {1} ({2}).", [r.message.paper_title || r.message.paper, r.message.assessment_name || r.message.assessment_plan, r.message.employee_group]), indicator: "green" });
				frappe.set_route("Form", "Drheal Assessment Plan", r.message.assessment_plan);
			}
		});
	}

	function uploadSyllabus() {
		if (!frappe.ui.FileUploader) return frappe.msgprint(__("The file uploader is unavailable. Refresh the page and try again."));
		new frappe.ui.FileUploader({
			dialog_title: __("Upload Syllabus"), allow_multiple: true,
			allow_toggle_private: false, make_attachments_public: false,
			restrictions: { allowed_file_types: [".pdf", ".docx", ".txt"] },
			on_success(file) {
				if (!state.syllabuses.some(item => item.file_url === file.file_url)) state.syllabuses.push(file);
				state.topicStatus = "loading";
				renderFile(); renderTopics(); renderPreview();
				api("extract_syllabus_topics", { syllabus_file: file.file_url }).then(response => {
					state.syllabusTopics[file.file_url] = (response.message?.topics || []).map(topic => ({...topic, source_file: file.file_name || file.name}));
					state.topics = Object.values(state.syllabusTopics).flat(); state.topicStatus = "ready"; renderTopics(); renderPreview();
				}).catch(() => { state.topicStatus = "failed"; renderTopics(); });
			},
		});
	}

	function generate() {
		const plan = selectedPlan();
		const counts = Object.fromEntries(Object.entries(state.typeCounts).filter(([, value]) => Number(value) > 0));
		const count = Object.values(counts).reduce((sum, value) => sum + Number(value), 0);
		if (!plan || !state.syllabuses.length || !count) return;
		const feedback = root.find(".qpg-feedback");
		feedback.text(__("Queueing your question papers…"));
		api("generate_model_papers", {
			assessment_plan: plan.name, syllabus_files: JSON.stringify(state.syllabuses.map(file => file.file_url)),
			paper_count: state.paperCount, question_count: count, duration_minutes: state.duration,
			question_types: JSON.stringify(Object.keys(counts)), question_type_counts: JSON.stringify(counts),
			question_type_marks: JSON.stringify(Object.fromEntries(Object.keys(counts).map(type => [type, Number(state.typeMarks[type])]))),
			difficulty_distribution: JSON.stringify(state.difficulty),
			question_difficulties: JSON.stringify(state.selectedDifficulty
				? Object.fromEntries(Array.from({length: count}, (_, index) => [String(index + 1), state.selectedDifficulty]))
				: {}),
		}).then(r => {
			if (r.message?.status === "queued") {
				feedback.text(__("Generation started for {0} paper(s). Status will update here.", [r.message.papers.length]));
				refreshRecent();
			}
		});
	}

	root.find(".qpg-dropzone").on("click", uploadSyllabus);
	root.find(".qpg-generate").on("click", generate);
	root.find(".qpg-refresh").on("click", refreshRecent);
	root.find(".qpg-help").on("click", () => frappe.msgprint(__("Upload a syllabus, choose an Employee Group Assessment Plan, set question counts and marks for each question type, then generate varied paper sets. Review or download completed papers on the right. Use applies a selected paper to its Assessment Plan.")));
	root.find(".qpg-generate").prop("disabled", true);
	api("get_model_paper_generator_data").then(r => {
		state.data = r.message || state.data;
		const firstPlan = state.data.assessment_plans[0];
		if (firstPlan) { state.assessmentPlan = firstPlan.name; state.employeeGroup = firstPlan.employee_group; }
		scaleMarksToPlan(); renderControls(); renderFile(); renderTopics(); renderTypes(); renderDifficulty(); renderPreview(); renderRecent(); pollIfNeeded();
	});
};
