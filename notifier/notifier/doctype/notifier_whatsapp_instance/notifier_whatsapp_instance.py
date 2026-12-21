# Copyright (c) 2025, royalsmb and contributors
# For license information, please see license.txt

import time
import uuid

import frappe
from frappe.model.document import Document

from notifier import wuzapi
from notifier.api import create_instance, reconcile_instance_status

# WuzAPI serves each QR code for about 20 seconds (the first one for 60) and
# drops the whole pairing session after roughly 160. A code written to the
# document is therefore dead long before the user has their phone out, which
# looks exactly like "nothing happens and no error is shown". So the QR is
# never persisted: connect_instance hands the live code straight to the form,
# and the form polls live_qr() for each next one until the scan lands.
QR_WAIT_SECONDS = 9
QR_POLL_INTERVAL = 1.5


class NotifierWhatsAppInstance(Document):
    def validate(self):
        if not self.token:
            self.token = str(uuid.uuid4())

    def after_insert(self):
        phone_number = getattr(self, "phone_number", None) or self.name
        create_instance(self.name, phone_number, self.token)


def _require_token(instance):
    token = wuzapi.instance_token(instance)
    if not token:
        frappe.throw(f"No WuzAPI token stored for instance {instance}")
    return token


def _current_qr(token):
    """The QR WuzAPI is serving right now, or None if it has none to give."""
    try:
        data = (wuzapi.session_qr(token) or {}).get("data") or {}
    except Exception:
        # /session/qr 500s in the window between connect and the first code.
        return None
    return data.get("QRCode") or data.get("qrcode") or None


def _session_state(token):
    """``(frappe_status, connected)`` for ``token``, tolerant of a dead gateway."""
    try:
        session = wuzapi.session_status(token)
    except Exception:
        return "Closed", False
    data = (session or {}).get("data", session) or {}
    connected = bool(data.get("connected", data.get("Connected")))
    return wuzapi.frappe_status_from_session(session), connected


def _mark_open(instance):
    frappe.db.set_value("Notifier WhatsApp Instance", instance, {"status": "Open", "qr_code": None})
    frappe.db.commit()


def _number_for(instance):
    """The instance's number, written the way the gateway reports JIDs.

    Reuses the sender's normaliser rather than stripping digits here. A second
    copy of that rule is what left every nine-digit country without a country
    code once already.
    """
    from notifier.notifier.doctype.notifier_whatsapp_message.notifier_whatsapp_message import (
        normalize_phone,
    )

    stored = frappe.db.get_value("Notifier WhatsApp Instance", instance, "phone_number")
    return normalize_phone(stored) if stored else ""


def _refuse_a_second_device(instance):
    """Stop a pairing that would cost this number its working session.

    Every scan links a new device, and WhatsApp allows a number only a few.
    When an operator meets a session that has stopped working, the obvious move
    is to make a fresh instance and scan again, and that is exactly what pushes
    the oldest device off the number: usually the one still being used. The
    programme then looks like it disconnects by itself, day after day, and
    scanning again makes it worse rather than better.

    So a number already paired somewhere else does not get a second code.
    Reconnecting the instance that holds it, or unlinking that one first, both
    work and neither spends a device.
    """
    number = _number_for(instance)
    if not number:
        # No number on the document yet, so there is nothing to compare and
        # nothing we could say that would help.
        return

    try:
        held = wuzapi.sessions_linked_to(number)
        mine = wuzapi.instance_token(instance)
        others = [u for u in held if u.get("token") != mine]
        names = [
            frappe.db.get_value(
                "Notifier WhatsApp Instance", {"token": u.get("token")}, "name"
            )
            or u.get("name")
            or "?"
            for u in others
        ]
    except Exception:
        # This is a safety net, not a permission check. A gateway we cannot
        # reach, or one too old to answer the admin call, must not be able to
        # stop somebody pairing a phone.
        frappe.logger().info("could not check linked devices for %s", instance)
        return

    if not names:
        return

    frappe.throw(
        f"{number} is already linked on {', '.join(sorted(names))}. "
        "WhatsApp allows a number only a few linked devices, and pairing it "
        "again would drop the oldest, which is usually the one still in use. "
        "Use that instance, or disconnect it first, then pair here."
    )


@frappe.whitelist()
def connect_instance(instance):
    """Open the WuzAPI session for ``instance`` and return its first QR code.

    Invoked by the "Connect WhatsApp" button in notifier_whatsapp_instance.js. The code
    comes back in the response rather than as an attachment, because it is only
    valid for a few seconds.
    """
    token = _require_token(instance)
    _refuse_a_second_device(instance)

    # Ensure the session is up. Re-connecting an active session may error; ignore.
    try:
        wuzapi.session_connect(token, immediate=True)
    except Exception:
        frappe.logger().info("session/connect no-op for %s", instance)

    # whatsmeow needs a moment after connecting before it emits the first code.
    deadline = time.monotonic() + QR_WAIT_SECONDS
    while True:
        qr_code = _current_qr(token)
        if qr_code:
            # Drop any stale attachment so the form cannot show an old code.
            frappe.db.set_value(
                "Notifier WhatsApp Instance", instance, {"status": "Connecting", "qr_code": None}
            )
            frappe.db.commit()
            return {
                "success": True,
                "qr": qr_code,
                "status": "Connecting",
                "message": "Scan this code now, it expires in seconds",
            }

        # No QR may mean the instance is already logged in.
        if _session_state(token)[0] == "Open":
            _mark_open(instance)
            return {
                "success": True,
                "qr": None,
                "status": "Open",
                "message": "Instance already connected",
            }

        if time.monotonic() >= deadline:
            break
        time.sleep(QR_POLL_INTERVAL)

    frappe.throw(
        f"No QR code returned by WuzAPI for {instance}. "
        "The session connected but no code was produced in time, so try again."
    )


@frappe.whitelist()
def live_qr(instance):
    """Current QR code and session state, for the form's pairing dialog.

    Cheap enough to call every few seconds. Never re-opens the session: when
    the pairing window has closed this reports it so the form can offer a
    fresh start rather than silently showing a dead code.
    """
    token = wuzapi.instance_token(instance)
    if not token:
        return {"status": "Closed", "connected": False, "qr": None}

    status, connected = _session_state(token)
    if status == "Open":
        _mark_open(instance)
        return {"status": "Open", "connected": True, "qr": None}

    if not connected:
        # The pairing window has closed. Record it here rather than leaving the
        # badge on "Connecting" until the two-minute reconcile cron catches up.
        if frappe.db.get_value("Notifier WhatsApp Instance", instance, "status") != status:
            frappe.db.set_value("Notifier WhatsApp Instance", instance, "status", status)
            frappe.db.commit()
        return {"status": status, "connected": False, "qr": None}

    return {"status": status, "connected": True, "qr": _current_qr(token)}


@frappe.whitelist()
def get_instance(instance_name=None):
    """Back-compat alias: connect and return the QR code."""
    if not instance_name:
        frappe.throw("Instance name is required")
    return connect_instance(instance_name)


@frappe.whitelist()
def refresh_qr_code(instance_name=None):
    """Log the session out and fetch a fresh QR code."""
    if not instance_name:
        frappe.throw("Instance name is required")

    token = wuzapi.instance_token(instance_name)
    if token:
        try:
            wuzapi.session_logout(token)
        except Exception:
            pass  # Ignore if there was nothing to log out of.

    return connect_instance(instance_name)


@frappe.whitelist()
def get_instance_status(instance):
    """Reconcile and return the live session status for ``instance``."""
    reconcile_instance_status(instance)
    token = wuzapi.instance_token(instance)
    return wuzapi.session_status(token) if token else {"state": "unknown"}


@frappe.whitelist()
def check_instance_status(instance_name=None):
    if not instance_name:
        frappe.throw("Instance name is required")
    token = wuzapi.instance_token(instance_name)
    return wuzapi.session_status(token) if token else {"state": "unknown"}


@frappe.whitelist()
def sync_groups(instance):
    """Fetch this instance's WhatsApp groups from WuzAPI into Notifier WhatsApp Group."""
    token = wuzapi.instance_token(instance)
    if not token:
        return {"fetched": 0, "new": 0}

    data = wuzapi.get_groups(token)
    groups = (data.get("data") or {}).get("Groups") or [] if isinstance(data, dict) else []

    new = 0
    for g in groups:
        jid = g.get("JID")
        if not jid:
            continue
        values = {
            "group_name": g.get("Name") or jid,
            "participant_count": len(g.get("Participants") or []),
        }
        existing = frappe.db.get_value(
            "Notifier WhatsApp Group", {"group_id": jid, "instance": instance}, "name"
        )
        if existing:
            frappe.db.set_value("Notifier WhatsApp Group", existing, values)
        else:
            doc = frappe.new_doc("Notifier WhatsApp Group")
            doc.group_id = jid
            doc.instance = instance
            doc.update(values)
            doc.insert(ignore_permissions=True)
            new += 1

    frappe.db.commit()
    return {"fetched": len(groups), "new": new}


@frappe.whitelist()
def check_connection(instance):
    """Reconcile status and, if connected, sync the instance's WhatsApp groups.

    Invoked by the "Check Connection" button.
    """
    status = reconcile_instance_status(instance)
    result = {"status": status}
    if status == "Open":
        try:
            result["groups"] = sync_groups(instance)
        except Exception:
            frappe.log_error(frappe.get_traceback(), "WuzAPI sync_groups")
    return result
