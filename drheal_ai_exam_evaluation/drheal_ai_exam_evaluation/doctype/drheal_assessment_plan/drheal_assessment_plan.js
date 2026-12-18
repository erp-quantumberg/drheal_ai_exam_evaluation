frappe.ui.form.on("Drheal Assessment Plan", {
	refresh(frm) {
		if (frm.is_new()) return;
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
