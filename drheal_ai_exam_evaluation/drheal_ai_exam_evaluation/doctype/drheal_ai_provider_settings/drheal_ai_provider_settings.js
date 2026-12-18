frappe.ui.form.on("Drheal AI Provider Settings", {
	refresh(frm) {
		const currentModel = frm.doc.model_name;
		frm.set_df_property("model_name", "options", currentModel ? `\n${currentModel}` : "");
		if (frm.is_new()) return;

		frm.add_custom_button(__("Fetch Models"), () => {
			if (frm.is_dirty()) {
				frappe.msgprint(__("Save provider settings before fetching models."));
				return;
			}
			frappe.call({
				method: "drheal_ai_exam_evaluation.services.exam_evaluation.llm.get_provider_models",
				args: { name: frm.doc.name },
				freeze: true,
				freeze_message: __("Fetching available models…"),
				callback(response) {
					const models = response.message?.models;
					if (!Array.isArray(models)) {
						frappe.msgprint(__("Could not read the model list returned by the provider."));
						return;
					}
					if (!models.length) {
						frappe.msgprint(__("No generation models were returned by this provider."));
						return;
					}
					if (currentModel && !models.includes(currentModel)) models.push(currentModel);
					models.sort();
					frm.set_df_property("model_name", "options", ["", ...models].join("\n"));
					frm.refresh_field("model_name");
					frappe.show_alert({ message: __("Loaded {0} models.", [models.length]), indicator: "green" });
				},
			});
		});
	},

	provider_name(frm) {
		frm.set_value("model_name", "");
		frm.set_df_property("model_name", "options", "");
		frm.refresh_field("model_name");
	},
});
