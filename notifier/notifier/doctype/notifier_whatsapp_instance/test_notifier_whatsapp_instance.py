# Copyright (c) 2025, royalsmb and Contributors
# See license.txt

"""Tests for the WhatsApp pairing flow.

WuzAPI serves each QR code for about 20 seconds and closes the pairing session
after roughly 160, so a code that is stored anywhere is dead before it is
scanned. These tests pin the behaviour that follows from that: the code is
handed to the browser and never written to the document, and the end of the
window is reported rather than left looking like a code that simply does not
work.

The gateway itself is stubbed. What is under test is the branching, which is
the part that fails silently.
"""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from notifier.notifier.doctype.notifier_whatsapp_instance import notifier_whatsapp_instance as wi

MODULE = "notifier.notifier.doctype.notifier_whatsapp_instance.notifier_whatsapp_instance"
QR = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="


def _session(connected=False, logged_in=False):
    return {"code": 200, "data": {"connected": connected, "loggedIn": logged_in}}


class TestWhatsAppInstance(FrappeTestCase):
    def setUp(self):
        # after_insert registers the instance with the live gateway.
        with patch(f"{MODULE}.create_instance"):
            self.instance = frappe.get_doc(
                {
                    "doctype": "Notifier WhatsApp Instance",
                    "label": "_Test Pairing",
                    "phone_number": "919000000000",
                }
            ).insert(ignore_permissions=True)
        self.name = self.instance.name

    def _status(self):
        return frappe.db.get_value("Notifier WhatsApp Instance", self.name, "status")

    def _qr_code(self):
        return frappe.db.get_value("Notifier WhatsApp Instance", self.name, "qr_code")

    # -- connect_instance ---------------------------------------------------

    def test_connect_returns_the_code_instead_of_storing_it(self):
        """The code goes to the browser; a stored one would be stale on arrival."""
        frappe.db.set_value("Notifier WhatsApp Instance", self.name, "qr_code", "/files/old.png")

        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_qr.return_value = {"data": {"QRCode": QR}}
            result = wi.connect_instance(self.name)

        self.assertEqual(result["qr"], QR)
        self.assertEqual(result["status"], "Connecting")
        self.assertNotIn("file_url", result)
        self.assertIsNone(
            self._qr_code(), "the stale attachment must be cleared, not replaced"
        )
        self.assertEqual(self._status(), "Connecting")

    def test_connect_reports_an_instance_that_is_already_paired(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_qr.return_value = {"data": {}}
            gw.session_status.return_value = _session(connected=True, logged_in=True)
            gw.frappe_status_from_session.return_value = "Open"
            result = wi.connect_instance(self.name)

        self.assertEqual(result["status"], "Open")
        self.assertIsNone(result["qr"])
        self.assertEqual(self._status(), "Open")

    def test_connect_raises_when_the_gateway_never_emits_a_code(self):
        with patch.object(wi, "QR_WAIT_SECONDS", 0), patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_qr.return_value = {"data": {}}
            gw.session_status.return_value = _session()
            gw.frappe_status_from_session.return_value = "Closed"
            with self.assertRaises(frappe.ValidationError):
                wi.connect_instance(self.name)

    def test_connect_without_a_token_raises(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = None
            with self.assertRaises(frappe.ValidationError):
                wi.connect_instance(self.name)

    # -- live_qr ------------------------------------------------------------

    def test_live_qr_serves_the_current_code_while_the_window_is_open(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_status.return_value = _session(connected=True)
            gw.frappe_status_from_session.return_value = "Connecting"
            gw.session_qr.return_value = {"data": {"QRCode": QR}}
            result = wi.live_qr(self.name)

        self.assertEqual(result["qr"], QR)
        self.assertTrue(result["connected"])
        self.assertEqual(result["status"], "Connecting")

    def test_live_qr_reports_and_records_the_closed_window(self):
        """Without this the badge sits on Connecting until the cron catches up."""
        frappe.db.set_value("Notifier WhatsApp Instance", self.name, "status", "Connecting")

        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_status.return_value = _session()
            gw.frappe_status_from_session.return_value = "Closed"
            result = wi.live_qr(self.name)

        self.assertFalse(result["connected"])
        self.assertIsNone(result["qr"], "a dead session must not hand back a code")
        self.assertEqual(result["status"], "Closed")
        self.assertEqual(self._status(), "Closed")

    def test_live_qr_marks_the_instance_open_once_the_scan_lands(self):
        frappe.db.set_value(
            "Notifier WhatsApp Instance", self.name, {"status": "Connecting", "qr_code": "/files/x.png"}
        )

        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_status.return_value = _session(connected=True, logged_in=True)
            gw.frappe_status_from_session.return_value = "Open"
            result = wi.live_qr(self.name)

        self.assertEqual(result["status"], "Open")
        self.assertIsNone(result["qr"])
        self.assertEqual(self._status(), "Open")
        self.assertIsNone(self._qr_code())

    def test_live_qr_is_quiet_when_there_is_no_token(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = None
            result = wi.live_qr(self.name)

        self.assertEqual(result, {"status": "Closed", "connected": False, "qr": None})

    def test_live_qr_survives_an_unreachable_gateway(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.session_status.side_effect = Exception("connection refused")
            result = wi.live_qr(self.name)

        self.assertEqual(result["status"], "Closed")
        self.assertFalse(result["connected"])
