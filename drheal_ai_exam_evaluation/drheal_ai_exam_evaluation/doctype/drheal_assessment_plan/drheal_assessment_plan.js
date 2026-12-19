frappe.ui.form.on("Drheal Assessment Plan", {
	refresh(frm) {
		if (frm.is_new()) return;
		if (frm.has_perm("write") && frm.doc.custom_question_paper) {
			const status = frm.doc.custom_question_paper_status || "Not Processed";
			const processing = status === "Processing";
			const label = status === "Extracted"
				? __("Re-extract Questions")
				: status === "Failed"
					? __("Retry Question Extraction")
					: status === "Queued"
						? __("Retry Queued Extraction")
						: processing
							? __("Question Extraction In Progress")
						: __("Extract Questions from Paper");
			const extract_button = frm.add_custom_button(label, () => {
				if (frm.is_dirty()) {
					frappe.msgprint(__("Save the Assessment Plan before extracting its questions."));
					return;
				}
				frappe.call({
					method: "drheal_ai_exam_evaluation.services.exam_evaluation.api.extract_native_question_paper",
					args: {
						assessment_plan: frm.doc.name,
						retry_queued: status === "Queued" ? 1 : 0,
						force: ["Extracted", "Failed"].includes(status) ? 1 : 0,
					},
					freeze: true,
					freeze_message: __("Queueing question paper extraction…"),
					callback(response) {
						if (response.message?.status === "queued") {
							frappe.show_alert({ message: __("Question extraction has started."), indicator: "blue" });
							frm.reload_doc();
						}
					},
				});
			});
			if (processing) extract_button.prop("disabled", true);
		}
		frm.add_custom_button(__("Generate Model Question Paper"), () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save the Assessment Plan before generating the paper."));
				return;
			}
			if (!frm.doc.custom_syllabus_file) {
				frappe.msgprint(__("Upload a syllabus on this Assessment Plan first."));
				return;
			}
			frappe.call({
				method: "drheal_ai_exam_evaluation.services.exam_evaluation.api.generate_model_question_paper",
				args: { assessment_plan: frm.doc.name },
				freeze: true,
				freeze_message: __("Queueing model question paper generation…"),
				callback(response) {
					if (response.message?.status === "queued") {
						frappe.show_alert({ message: __("Model question paper generation has started."), indicator: "blue" });
						frm.reload_doc();
					}
				},
			});
		}, __("AI Model Paper"));
	},
});
