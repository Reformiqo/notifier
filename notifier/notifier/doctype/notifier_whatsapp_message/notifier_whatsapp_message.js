// Copyright (c) 2025, royalsmb and contributors
// For license information, please see license.txt

// Sending happens server-side (NotifierWhatsAppMessage.after_insert -> WuzAPI).
const SEND_METHOD = "notifier.notifier.doctype.notifier_whatsapp_message.notifier_whatsapp_message.resend";

frappe.ui.form.on("Notifier WhatsApp Message", {
	setup(frm) {
		// Only offer groups that belong to the selected instance.
		frm.set_query("group", function () {
			return { filters: { instance: frm.doc.instance } };
		});
	},

	refresh(frm) {
		if (frm.is_new() || frm.doc.status !== "Failed") return;
		// Called through frappe.call rather than frm.call: frm.call would feed
		// the plain-object response into frm.set_value and dirty the form.
		frm.add_custom_button(__("Retry Send"), function () {
			frappe.call({
				method: SEND_METHOD,
				args: { name: frm.doc.name },
				freeze: true,
				freeze_message: __("Sending..."),
				callback: function (r) {
					const res = r.message || {};
					if (res.status === "Sent") {
						frappe.show_alert({ message: __("Sent"), indicator: "green" });
					} else {
						frappe.msgprint({
							title: __("Still not sent"),
							message: res.failure_reason || __("The send failed again."),
							indicator: "orange",
						});
					}
					frm.reload_doc();
				},
			});
		});
	},
});
