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

from notifier import wuzapi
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
            gw.sessions_linked_to.return_value = []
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
            gw.sessions_linked_to.return_value = []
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
            gw.sessions_linked_to.return_value = []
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


class TestOneLinkedDevicePerNumber(FrappeTestCase):
    """A number already paired somewhere must not be handed a second code.

    WhatsApp allows a number only a few linked devices and silently drops the
    oldest past that, which is why the programme appeared to disconnect itself
    every morning: somebody met a dead session, made a fresh instance, scanned,
    and that scan evicted the device still carrying the traffic.
    """

    def setUp(self):
        with patch(f"{MODULE}.create_instance"):
            self.doc = frappe.get_doc(
                {
                    "doctype": "Notifier WhatsApp Instance",
                    "label": "_Test Second Device",
                    "phone_number": "919870051201",
                }
            ).insert(ignore_permissions=True)
        self.name = self.doc.name

    def _connect(self, gw):
        gw.session_qr.return_value = {"data": {"QRCode": QR}}
        return wi.connect_instance(self.name)

    def test_a_number_linked_elsewhere_does_not_get_a_second_code(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "mine"
            gw.sessions_linked_to.return_value = [{"token": "theirs", "name": "5qch3fl4lb"}]
            with self.assertRaises(frappe.ValidationError) as caught:
                self._connect(gw)

        message = str(caught.exception)
        self.assertIn("919870051201", message)
        self.assertIn("5qch3fl4lb", message, "the operator has to be told which one to use")
        gw.session_connect.assert_not_called()

    def test_the_instance_that_holds_the_number_may_still_reconnect(self):
        """Otherwise an instance could never recover its own dropped socket."""
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "mine"
            gw.sessions_linked_to.return_value = [{"token": "mine", "name": self.name}]
            result = self._connect(gw)

        self.assertEqual(result["qr"], QR)

    def test_nothing_linked_anywhere_pairs_as_before(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "mine"
            gw.sessions_linked_to.return_value = []
            result = self._connect(gw)

        self.assertEqual(result["qr"], QR)

    def test_an_unreachable_gateway_does_not_block_pairing(self):
        """The guard is a safety net. It must never be the reason nobody can pair."""
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "mine"
            gw.sessions_linked_to.side_effect = Exception("connection refused")
            result = self._connect(gw)

        self.assertEqual(result["qr"], QR)

    def test_an_instance_with_no_number_is_not_blocked(self):
        frappe.db.set_value("Notifier WhatsApp Instance", self.name, "phone_number", "")
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "mine"
            result = self._connect(gw)

        self.assertEqual(result["qr"], QR)
        gw.sessions_linked_to.assert_not_called()

    def test_a_national_number_is_compared_the_way_the_gateway_writes_it(self):
        """The document may hold ten digits where the JID carries twelve."""
        frappe.db.set_value("Notifier WhatsApp Instance", self.name, "phone_number", "9870051201")
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "mine"
            gw.sessions_linked_to.return_value = []
            self._connect(gw)

        gw.sessions_linked_to.assert_called_once_with("919870051201")


class TestSessionsLinkedTo(FrappeTestCase):
    """Only a handset WhatsApp still counts as linked occupies a device slot."""

    def _users(self):
        return [
            {"jid": "919870051201:3@s.whatsapp.net", "loggedIn": True, "token": "live"},
            {"jid": "919870051201:9@s.whatsapp.net", "loggedIn": False, "token": "dead"},
            {"jid": "918866002015:1@s.whatsapp.net", "loggedIn": True, "token": "other"},
            {"jid": "", "loggedIn": False, "token": "never-paired"},
        ]

    def test_only_a_still_paired_handset_counts(self):
        with patch("notifier.wuzapi.list_users", return_value=self._users()):
            held = wuzapi.sessions_linked_to("919870051201")

        self.assertEqual([u["token"] for u in held], ["live"],
                         "an unlinked registration holds no device and must not block pairing")

    def test_another_number_is_not_counted(self):
        with patch("notifier.wuzapi.list_users", return_value=self._users()):
            held = wuzapi.sessions_linked_to("918866002015")

        self.assertEqual([u["token"] for u in held], ["other"])

    def test_a_number_nobody_has_paired_comes_back_empty(self):
        with patch("notifier.wuzapi.list_users", return_value=self._users()):
            self.assertEqual(wuzapi.sessions_linked_to("919999999999"), [])
