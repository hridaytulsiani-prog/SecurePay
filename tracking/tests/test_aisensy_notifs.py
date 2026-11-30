from unittest.mock import patch

import requests
from django.test import TestCase, override_settings

from tracking.api.v1 import notifs
from tracking.models.whatsapp_log import WhatsAppMessageLog


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = str(payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")

    def json(self):
        return self._payload


@override_settings(AISENSY_API_KEY="test-key", AISENSY_DELIVERY_CAMPAIGN_NAME="test-campaign")
class AiSensyTemplateTests(TestCase):
    @patch("tracking.api.v1.notifs.requests.post")
    def test_sends_aisensy_payload_and_logs_sent(self, mock_post):
        mock_post.return_value = FakeResponse({"success": True, "messageId": "mid-123"})

        data = notifs.send_whatsapp_template(
            "9876543210",
            body_parameters=["Delhivery", "https://example.com/enquiry"],
            receiver_name="Kunal",
            purpose="delivery_enquiry",
            order_id="ORD1",
        )

        self.assertEqual(data["messageId"], "mid-123")
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], notifs.AISENSY_API_URL)
        payload = kwargs["json"]
        self.assertEqual(payload["apiKey"], "test-key")
        self.assertEqual(payload["campaignName"], "test-campaign")
        self.assertEqual(payload["destination"], "919876543210")
        self.assertEqual(payload["userName"], "Kunal")
        self.assertEqual(payload["templateParams"], ["Delhivery", "https://example.com/enquiry"])

        log = WhatsAppMessageLog.objects.get(order_id="ORD1")
        self.assertEqual(log.status, "sent")
        self.assertEqual(log.to_number, "919876543210")
        self.assertEqual(log.wa_message_id, "mid-123")

    @patch("tracking.api.v1.notifs.requests.post")
    def test_failed_send_logs_failed_and_reraises(self, mock_post):
        mock_post.side_effect = requests.ConnectionError("down")

        with self.assertRaises(requests.ConnectionError):
            notifs.send_whatsapp_template(
                "9876543210",
                body_parameters=["Delhivery", "https://example.com/enquiry"],
                purpose="delivery_enquiry",
                order_id="ORD2",
            )

        log = WhatsAppMessageLog.objects.get(order_id="ORD2")
        self.assertEqual(log.status, "failed")
        self.assertIn("down", log.error)
