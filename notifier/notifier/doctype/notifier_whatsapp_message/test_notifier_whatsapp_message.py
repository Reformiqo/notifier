# Copyright (c) 2025, royalsmb and Contributors
# See license.txt

from unittest.mock import patch

import frappe
import requests
from frappe.tests.utils import FrappeTestCase

from notifier import wuzapi
from notifier.notifier.doctype.notifier_whatsapp_message import notifier_whatsapp_message as wm
from notifier.notifier.doctype.notifier_whatsapp_message.notifier_whatsapp_message import normalize_phone as wi_normalize

MODULE = "notifier.notifier.doctype.notifier_whatsapp_message.notifier_whatsapp_message"

NO_SESSION = requests.HTTPError(
    'WuzAPI 500 on /chat/send/text: {"code":500,"error":"no session","success":false}'
)


def _session(linked, connected):
    return {"data": {"loggedIn": linked, "connected": connected}}


class TestWhatsAppMessage(FrappeTestCase):
    def setUp(self):
        with patch("notifier.notifier.doctype.notifier_whatsapp_instance.notifier_whatsapp_instance.create_instance"):
            self.instance = frappe.get_doc(
                {
                    "doctype": "Notifier WhatsApp Instance",
                    "label": "Send Test",
                    "phone_number": "919999999999",
                    "token": "tok",
                }
            ).insert(ignore_permissions=True)

    def _message(self, gateway, token="tok"):
        """Insert a text message with ``gateway`` standing in for WuzAPI."""
        with patch(f"{MODULE}.wuzapi", gateway):
            gateway.instance_token.return_value = token
            gateway.is_no_session.side_effect = wuzapi.is_no_session
            doc = frappe.get_doc(
                {
                    "doctype": "Notifier WhatsApp Message",
                    "instance": self.instance.name,
                    "to": "919999999999",
                    "content_type": "text",
                    "message": "hello",
                }
            ).insert(ignore_permissions=True)
        doc.reload()
        return doc

    # --- the fault that hid the dead instance --------------------------------

    def test_a_failed_send_keeps_the_message(self):
        """Throwing from after_insert used to roll the row back, leaving nothing."""
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = NO_SESSION
            gw.revive_session.return_value = False
            doc = self._message(gw)

        self.assertTrue(frappe.db.exists("Notifier WhatsApp Message", doc.name))
        self.assertEqual(doc.status, "Failed")

    def test_no_session_is_explained_not_echoed(self):
        """The reader of the list view needs an instruction, not a 500 body."""
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = NO_SESSION
            gw.revive_session.return_value = False
            doc = self._message(gw)

        self.assertIn("not connected", doc.failure_reason)
        self.assertIn("scan the pairing code", doc.failure_reason)
        self.assertNotIn("500", doc.failure_reason)

    # --- recovery ------------------------------------------------------------

    def test_a_dropped_socket_is_reconnected_and_the_send_retried(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = [NO_SESSION, {"data": {"Id": "WAMID-2"}}]
            gw.revive_session.return_value = True
            doc = self._message(gw)

        self.assertEqual(gw.send_text.call_count, 2)
        self.assertEqual(doc.status, "Sent")
        self.assertEqual(doc.message_id, "WAMID-2")

    def test_the_retry_happens_once_and_then_stops(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = NO_SESSION
            gw.revive_session.return_value = True
            doc = self._message(gw)

        self.assertEqual(gw.send_text.call_count, 2)
        self.assertEqual(doc.status, "Failed")

    def test_an_unlinked_handset_is_not_retried(self):
        """Reconnecting cannot help a session nobody has scanned."""
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = NO_SESSION
            gw.revive_session.return_value = False
            doc = self._message(gw)

        self.assertEqual(gw.send_text.call_count, 1)
        self.assertEqual(doc.status, "Failed")

    def test_an_ordinary_error_is_not_retried(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = requests.HTTPError("WuzAPI 400: bad phone")
            doc = self._message(gw)

        self.assertEqual(gw.send_text.call_count, 1)
        gw.revive_session.assert_not_called()
        self.assertEqual(doc.status, "Failed")
        self.assertIn("bad phone", doc.failure_reason)

    # --- the happy path ------------------------------------------------------

    def test_a_sent_message_records_its_id(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.return_value = {"data": {"Id": "WAMID-1"}}
            doc = self._message(gw)

        self.assertEqual(doc.status, "Sent")
        self.assertEqual(doc.message_id, "WAMID-1")
        self.assertFalse(doc.failure_reason)

    def test_a_missing_token_never_reaches_the_gateway(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            doc = self._message(gw, token=None)

        gw.send_text.assert_not_called()
        self.assertEqual(doc.status, "Failed")
        self.assertIn("No WuzAPI token", doc.failure_reason)

    # --- retrying by hand ----------------------------------------------------

    def test_resend_clears_the_failure_once_the_instance_is_back(self):
        with patch(f"{MODULE}.wuzapi") as gw:
            gw.send_text.side_effect = NO_SESSION
            gw.revive_session.return_value = False
            doc = self._message(gw)
        self.assertEqual(doc.status, "Failed")

        with patch(f"{MODULE}.wuzapi") as gw:
            gw.instance_token.return_value = "tok"
            gw.send_text.return_value = {"data": {"Id": "WAMID-3"}}
            result = wm.resend(doc.name)

        self.assertEqual(result["status"], "Sent")
        self.assertFalse(frappe.db.get_value("Notifier WhatsApp Message", doc.name, "failure_reason"))


class TestSessionRecovery(FrappeTestCase):
    """wuzapi.revive_session decides whether a retry is worth making."""

    def test_a_linked_handset_with_a_dropped_socket_is_reconnected(self):
        with patch.object(wuzapi, "session_status", return_value=_session(True, False)), patch.object(
            wuzapi, "session_connect"
        ) as connect:
            self.assertTrue(wuzapi.revive_session("tok"))
        connect.assert_called_once()

    def test_an_unlinked_session_is_left_alone(self):
        with patch.object(wuzapi, "session_status", return_value=_session(False, False)), patch.object(
            wuzapi, "session_connect"
        ) as connect:
            self.assertFalse(wuzapi.revive_session("tok"))
        connect.assert_not_called()

    def test_a_live_socket_is_not_reconnected(self):
        """Connected but refusing to send is a different fault; do not churn it."""
        with patch.object(wuzapi, "session_status", return_value=_session(True, True)), patch.object(
            wuzapi, "session_connect"
        ) as connect:
            self.assertFalse(wuzapi.revive_session("tok"))
        connect.assert_not_called()

    def test_an_unreachable_gateway_is_not_revivable(self):
        with patch.object(wuzapi, "session_status", side_effect=OSError("connection refused")):
            self.assertFalse(wuzapi.revive_session("tok"))

    def test_a_failed_reconnect_reports_false(self):
        with patch.object(wuzapi, "session_status", return_value=_session(True, False)), patch.object(
            wuzapi, "session_connect", side_effect=OSError("boom")
        ):
            self.assertFalse(wuzapi.revive_session("tok"))

    def test_no_session_is_recognised_whatever_the_wrapper(self):
        self.assertTrue(wuzapi.is_no_session(NO_SESSION))
        self.assertTrue(wuzapi.is_no_session(Exception('{"error":"No Session"}')))
        self.assertFalse(wuzapi.is_no_session(Exception("WuzAPI 400: bad phone")))


class TestNationalNumbers(FrappeTestCase):
    """A number typed the way people type it locally has no country code."""

    def _as(self, code, number):
        with patch.object(frappe.db, "get_single_value", return_value=code):
            return wi_normalize(number)

    def test_an_indian_ten_digit_number_gets_its_code(self):
        self.assertEqual(self._as("91", "9876543210"), "919876543210")

    def test_a_mozambican_nine_digit_number_gets_its_code(self):
        """Nine digits used to pass through bare, which WhatsApp cannot route."""
        self.assertEqual(self._as("258", "879200123"), "258879200123")

    def test_a_number_that_already_carries_its_code_is_left_alone(self):
        self.assertEqual(self._as("258", "258879200123"), "258879200123")

    def test_a_trunk_zero_is_dropped_before_the_code_goes_on(self):
        self.assertEqual(self._as("258", "0879200123"), "258879200123")

    def test_punctuation_is_not_a_digit(self):
        self.assertEqual(self._as("258", "+258 87 920 0123"), "258879200123")

    def test_something_too_short_to_be_a_phone_number_is_left_alone(self):
        self.assertEqual(self._as("258", "12345"), "12345")

    def test_no_country_code_configured_falls_back_rather_than_crashing(self):
        self.assertEqual(self._as("", "9876543210"), "919876543210")


class TestEventSubscription(FrappeTestCase):
    def test_connect_subscribes_to_everything(self):
        """["Message"] silences Connected and QR, so a scan is never reported."""
        with patch.object(wuzapi, "_request") as request:
            wuzapi.session_connect("tok")
        _method, _path = request.call_args[0][:2]
        self.assertEqual(request.call_args[1]["json"]["Subscribe"], ["All"])
