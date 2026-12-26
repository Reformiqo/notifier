// Copyright (c) 2025, royalsmb and contributors
// For license information, please see license.txt

// WuzAPI rotates the pairing code every ~20s and closes the window after
// ~160s, so the code is shown live in a dialog and re-fetched while it is
// open. Nothing is stored on the document: a saved code is dead on arrival.
const QR_POLL_MS = 3000;

// Called through frappe.call with the full path rather than frm.call: frm.call
// feeds a plain-object response into frm.set_value, which would push these
// transport fields onto the form and leave it dirty.
const WA_METHOD = "notifier.notifier.doctype.notifier_whatsapp_instance.notifier_whatsapp_instance.";

function qr_src(qr) {
	return qr.indexOf("data:") === 0 ? qr : "data:image/png;base64," + qr;
}

function render_qr(dialog, qr) {
	dialog.fields_dict.qr_area.$wrapper.html(`
		<div class="text-center">
			<img src="${qr_src(qr)}" alt="${__("WhatsApp pairing code")}"
				style="width: 264px; height: 264px; image-rendering: pixelated;">
			<p class="text-muted small" style="margin-top: 12px;">
				${__("On the phone: WhatsApp &rarr; Linked devices &rarr; Link a device.")}<br>
				${__("The code refreshes itself. Keep this window open until it connects.")}
			</p>
			<p class="text-muted small wa-qr-state">${__("Waiting for the scan...")}</p>
		</div>
	`);
}

function render_expired(dialog, frm) {
	dialog.fields_dict.qr_area.$wrapper.html(`
		<div class="text-center">
			<p>${__("This pairing window has closed without a scan.")}</p>
			<button class="btn btn-primary btn-sm wa-qr-restart">
				${__("Get a new code")}
			</button>
		</div>
	`);
	dialog.fields_dict.qr_area.$wrapper.find(".wa-qr-restart").on("click", function () {
		dialog.hide();
		start_pairing(frm);
	});
}

function poll_qr(frm, dialog, state) {
	frappe
		.call({
			method: WA_METHOD + "live_qr",
			args: { instance: frm.doc.name },
		})
		.then(function (r) {
			const res = (r && r.message) || {};
			if (!dialog.display) return;

			if (res.status === "Open") {
				clearInterval(state.timer);
				dialog.hide();
				frappe.show_alert({
					message: __("WhatsApp connected"),
					indicator: "green",
				});
				frm.reload_doc();
				return;
			}

			if (res.qr) {
				if (res.qr !== state.qr) {
					state.qr = res.qr;
					render_qr(dialog, res.qr);
				}
				return;
			}

			if (!res.connected) {
				clearInterval(state.timer);
				render_expired(dialog, frm);
			}
		});
}

function open_qr_dialog(frm, qr) {
	const state = { qr: qr, timer: null };
	const dialog = new frappe.ui.Dialog({
		title: __("Link WhatsApp"),
		fields: [{ fieldtype: "HTML", fieldname: "qr_area" }],
		// Stop polling the gateway the moment the user walks away.
		onhide: function () {
			clearInterval(state.timer);
		},
	});

	dialog.show();
	render_qr(dialog, qr);
	state.timer = setInterval(function () {
		poll_qr(frm, dialog, state);
	}, QR_POLL_MS);
}

function start_pairing(frm) {
	frappe.call({
		method: WA_METHOD + "connect_instance",
		args: { instance: frm.doc.name },
		freeze: true,
		freeze_message: __("Opening the WhatsApp session..."),
		callback: function (r) {
			const res = (r && r.message) || {};
			if (res.status === "Open" || !res.qr) {
				frappe.show_alert({
					message: __("This instance is already connected"),
					indicator: "green",
				});
				frm.reload_doc();
				return;
			}
			open_qr_dialog(frm, res.qr);
		},
	});
}

frappe.ui.form.on("Notifier WhatsApp Instance", {
	refresh(frm) {
		if (frm.is_new()) return;

		// Show a live pairing code (only while not yet connected).
		if (frm.doc.status !== "Open") {
			frm.add_custom_button(__("Connect WhatsApp"), function () {
				start_pairing(frm);
			});
		}

		// Close the connection on purpose: only a System Manager, and it then stays closed
		// (Keep Connected off) until Connect WhatsApp
		if (frm.doc.status === "Open" && frappe.user.has_role("System Manager")) {
			frm.add_custom_button(__("Disconnect"), function () {
				frappe.confirm(
					__("Disconnect this WhatsApp instance? It stays closed until Connect WhatsApp."),
					function () {
						frappe.call({
							method: WA_METHOD + "disconnect_instance",
							args: { instance: frm.doc.name },
							freeze: true,
						}).then(function () {
							frm.reload_doc();
						});
					}
				);
			});
		}

		// Pull live connection state from WuzAPI and, if connected, sync groups.
		frm.add_custom_button(__("Check Connection"), function () {
			frm.call({
				method: "check_connection",
				args: { instance: frm.doc.name },
				freeze: true,
				freeze_message: __("Checking connection & syncing groups..."),
				callback: function (r) {
					const g = r.message && r.message.groups;
					if (g) {
						frappe.show_alert({
							message: __("Synced {0} groups ({1} new)", [g.fetched, g.new]),
							indicator: "green",
						});
					}
					frm.reload_doc();
				},
			});
		});

		// Auto-reconcile once when the form opens and it isn't Open yet, so the
		// badge flips to "Open" after a scan without waiting for the scheduler.
		if (frm.doc.status !== "Open" && !frm.__wa_checked) {
			frm.__wa_checked = true;
			frm.call({
				method: "get_instance_status",
				args: { instance: frm.doc.name },
			}).then(function () {
				if (frm.doc.status !== "Open") frm.reload_doc();
			});
		}
	},
});
