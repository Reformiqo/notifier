# Copyright (c) 2025, royalsmb and contributors
# For license information, please see license.txt

import re

import frappe
from frappe.model.document import Document

from notifier import wuzapi
from notifier.api import send_media_message

STATUS_SENT = "Sent"
STATUS_FAILED = "Failed"

NOT_CONNECTED = (
    "WhatsApp instance {instance} is not connected. Open it in Notifier, "
    "click Connect WhatsApp and scan the pairing code with the handset."
)


# A national number is shorter than any international one, and how much
# shorter depends on the country: India writes ten digits, Mozambique nine,
# Kenya nine. Both become twelve once the country code is on the front. Taking
# only ten-digit numbers as national silently left every nine-digit one without
# a country code, which WhatsApp cannot route, so a whole country's worth of
# recipients failed while Indian ones worked.
NATIONAL_MIN = 7
NATIONAL_MAX = 10


def normalize_phone(phone):
    """Digits only, no trunk zero, and the default country code on a bare
    national number (WhatsApp needs the full international number)."""
    phone = re.sub(r"^0+", "", re.sub(r"\D", "", phone or ""))
    if NATIONAL_MIN <= len(phone) <= NATIONAL_MAX:
        # get_single_value returns "" (not None) for a never-saved field, so
        # fall back to the field default on any empty value.
        code = frappe.db.get_single_value("Notifier WhatsApp Settings", "default_country_code")
        code = re.sub(r"\D", "", code or "") or "91"
        phone = f"{code}{phone}"
    return phone


class NotifierWhatsAppMessage(Document):
    def validate(self):
        # When sending to a group, the target is the group's JID.
        if self.get("send_to") == "Group" and self.get("group"):
            self.to = frappe.db.get_value("Notifier WhatsApp Group", self.group, "group_id")
        # WuzAPI wants digits only: drop +, spaces, dashes and any trunk zero.
        if self.to and "@" not in self.to:
            self.to = normalize_phone(self.to)

    def after_insert(self):
        self.send()

    def send(self):
        if self.content_type == "text":
            return self.send_text_message()
        return send_media_message(self.name)

    def send_text_message(self):
        return self.dispatch(lambda token: wuzapi.send_text(token, self.to, self.message))

    def dispatch(self, send):
        """Send through WuzAPI and record the outcome on this message.

        A failure is recorded, never raised. after_insert runs inside the
        caller's transaction, so throwing here would roll this very row back and
        destroy the only evidence the attempt happened, which is how a dead
        instance came to look like silence rather than an error.
        """
        token = wuzapi.instance_token(self.instance)
        if not token:
            return self.mark_failed(f"No WuzAPI token is stored for instance {self.instance}.")

        try:
            response = send(token)
        except Exception as first:
            if not (wuzapi.is_no_session(first) and wuzapi.revive_session(token)):
                return self.mark_failed(self.explain(first))
            # The socket was down but the handset is still linked, so the
            # reconnect above should have restored it. One retry, then stop.
            try:
                response = send(token)
            except Exception as second:
                return self.mark_failed(self.explain(second))

        return self.mark_sent(response)

    def mark_sent(self, response):
        values = {"status": STATUS_SENT, "failure_reason": None}
        data = response.get("data") if isinstance(response, dict) else None
        message_id = (data or {}).get("Id")
        if message_id:
            values["message_id"] = message_id
        self.db_set(values)
        return response

    def mark_failed(self, reason):
        frappe.log_error(
            title="WhatsApp Message Error",
            message=f"{reason}\n\n{frappe.get_traceback(with_context=True)}",
            reference_doctype=self.doctype,
            reference_name=self.name,
        )
        self.db_set({"status": STATUS_FAILED, "failure_reason": reason})
        # alert=True is a toast, not a dialog, so a bulk alert run is not
        # interrupted and msgprint cannot roll the transaction back.
        frappe.msgprint(f"WhatsApp not sent: {reason}", indicator="orange", alert=True)
        return None

    def explain(self, exc):
        """The failure in words the person reading the list view can act on."""
        if wuzapi.is_no_session(exc):
            return NOT_CONNECTED.format(instance=self.instance)
        return str(exc)


@frappe.whitelist()
def resend(name):
    """Try a failed message again, once the instance has been reconnected."""
    doc = frappe.get_doc("Notifier WhatsApp Message", name)
    doc.check_permission("write")
    doc.send()
    doc.reload()
    return {"status": doc.status, "failure_reason": doc.failure_reason}
