import tempfile
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from adminpanel.api.v1.contact_views import _serialize, ContactMessageSubmitView
from adminpanel.models import ContactMessage


def _request(data, files=None, ip="10.20.30.40"):
    return SimpleNamespace(data=data, FILES=files or {}, META={"REMOTE_ADDR": ip, "HTTP_USER_AGENT": "test-agent"})


def _payload(**overrides):
    payload = {
        "name": "Kunal Singh",
        "email": "kunal@example.com",
        "order_id": "ORD-REFUND-1",
        "message": "I want to return these shoes, size is wrong.",
    }
    payload.update(overrides)
    return payload


def _photo(name="proof.png", size=1024):
    return SimpleUploadedFile(name, b"\x89PNG\r\n\x1a\n" + b"0" * size, content_type="image/png")


class ContactTopicTests(TestCase):
    def post(self, ip, data, files=None):
        return ContactMessageSubmitView().post(_request(data, files=files, ip=ip))

    def test_return_refund_topic_is_stored_and_serialized(self):
        response = self.post("10.20.30.41", _payload(topic="Return / refund request"))
        self.assertEqual(response.status_code, 201)
        message = ContactMessage.objects.get()
        self.assertEqual(message.topic, "Return / refund request")
        self.assertEqual(message.order_id, "ORD-REFUND-1")
        self.assertEqual(_serialize(message)["topic"], "Return / refund request")

    def test_topic_is_optional_for_backward_compatibility(self):
        response = self.post("10.20.30.42", _payload())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(ContactMessage.objects.get().topic, "")

    def test_topic_is_truncated_to_max_length(self):
        response = self.post("10.20.30.43", _payload(topic="R" * 100))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(ContactMessage.objects.get().topic), 80)

    def test_photo_proof_is_accepted_and_exposed(self):
        with tempfile.TemporaryDirectory() as media_root:
            with self.settings(MEDIA_ROOT=media_root):
                response = self.post(
                    "10.20.30.44",
                    _payload(topic="Return / refund request"),
                    files={"attachment": _photo()},
                )
        self.assertEqual(response.status_code, 201)
        message = ContactMessage.objects.get()
        self.assertTrue(message.attachment.name.endswith(".png"))
        self.assertTrue(_serialize(message)["attachment_url"].endswith(message.attachment.name))

    def test_non_image_attachment_is_rejected(self):
        response = self.post(
            "10.20.30.45",
            _payload(topic="Return / refund request"),
            files={"attachment": SimpleUploadedFile("note.txt", b"hello", content_type="text/plain")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(ContactMessage.objects.count(), 0)
