from datetime import timedelta
from types import SimpleNamespace

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from adminpanel.api.v1.contact_views import ContactMessageSubmitView, _serialize
from adminpanel.models import ContactMessage


def _request(data, ip="10.20.30.40"):
    return SimpleNamespace(data=data, FILES={}, META={"REMOTE_ADDR": ip, "HTTP_USER_AGENT": "test-agent"})


def _payload(**overrides):
    payload = {
        "kind": "call",
        "name": "Asha Rao",
        "email": "asha@example.com",
        "business_name": "Asha Boutique",
        "phone": "+91 98765 43210",
        "preferred_date": (timezone.localdate() + timedelta(days=2)).isoformat(),
        "preferred_time": "15:30",
        "message": "I want to try EscroSafe for my store.",
    }
    payload.update(overrides)
    return payload


class CallRequestTests(TestCase):
    def post(self, data, ip="10.20.30.41"):
        return ContactMessageSubmitView().post(_request(data, ip=ip))

    @override_settings(CALL_REQUEST_NOTIFY_EMAIL="team@example.com", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_call_request_saved_and_team_notified(self):
        response = self.post(_payload())
        self.assertEqual(response.status_code, 201)
        message = ContactMessage.objects.get()
        self.assertEqual(message.kind, "call")
        self.assertEqual(message.source, "merchant")
        self.assertEqual(message.call_status, "requested")
        self.assertEqual(message.business_name, "Asha Boutique")
        self.assertEqual(_serialize(message)["preferred_time"], "15:30")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["team@example.com"])

    def test_call_request_without_alert_email_still_saves(self):
        self.assertEqual(self.post(_payload()).status_code, 201)

    def test_rejects_bad_phone_slot_and_dates(self):
        today = timezone.localdate()
        for override in (
            {"phone": "abc"},
            {"preferred_time": "25:99"},
            {"preferred_time": ""},
            {"preferred_date": (today - timedelta(days=1)).isoformat()},
            {"preferred_date": (today + timedelta(days=90)).isoformat()},
            {"preferred_date": "not-a-date"},
            {"business_name": ""},
            {"message": "   "},
        ):
            response = self.post(_payload(**override))
            self.assertEqual(response.status_code, 400, override)
        self.assertEqual(ContactMessage.objects.count(), 0)

    def test_plain_message_still_requires_message_text(self):
        response = self.post({"name": "A", "email": "a@example.com", "message": ""})
        self.assertEqual(response.status_code, 400)


class CallConfirmTests(TestCase):
    def make_call(self):
        return ContactMessage.objects.create(
            source="merchant", kind="call", call_status="requested", name="Asha Rao", email="asha@example.com",
            business_name="Asha Boutique", phone="9876543210",             preferred_date=timezone.localdate() + timedelta(days=2), preferred_time="15:30", topic="Call request", message="",
        )

    def confirm(self, message, data):
        from adminpanel.api.v1.contact_views import AdminContactCallConfirmView

        request = SimpleNamespace(data=data, admin_user=None)
        # Skip the admin login check; only the confirm logic is under test.
        return AdminContactCallConfirmView.post.__wrapped__(AdminContactCallConfirmView(), request, message.id) \
            if hasattr(AdminContactCallConfirmView.post, "__wrapped__") else AdminContactCallConfirmView().post(request, message.id)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_confirm_sets_status_and_emails_with_calendar_file(self):
        message = self.make_call()
        when = (timezone.localdate() + timedelta(days=2)).isoformat() + "T15:00"
        response = self.confirm(message, {"call_at": when, "meet_link": "https://meet.google.com/abc-defg-hij"})
        self.assertEqual(response.status_code, 200)
        message.refresh_from_db()
        self.assertEqual(message.call_status, "confirmed")
        self.assertEqual(message.meet_link, "https://meet.google.com/abc-defg-hij")
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["asha@example.com"])
        self.assertIn("3:00 PM IST".replace("3:", "03:"), sent.body)
        self.assertEqual(sent.attachments[0][0], "escrosafe-call.ics")
        self.assertEqual(message.replies.count(), 1)

    def test_confirm_rejects_past_or_missing_time(self):
        message = self.make_call()
        for data in ({}, {"call_at": "2020-01-01T10:00"}, {"call_at": "garbage"}):
            self.assertEqual(self.confirm(message, data).status_code, 400, data)
        message.refresh_from_db()
        self.assertEqual(message.call_status, "requested")


class SenderTests(TestCase):
    @override_settings(DEFAULT_FROM_EMAIL="EscroSafe <partnerships@escrosafe.com>", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_sent_from_default_from_email_with_attachment(self):
        from adminpanel.mailer import send_email

        send_email("asha@example.com", "Hi", "Body", attachments=[("a.ics", "BEGIN", "text/calendar")])
        self.assertEqual(mail.outbox[0].from_email, "EscroSafe <partnerships@escrosafe.com>")
        self.assertEqual(mail.outbox[0].attachments[0][0], "a.ics")


class CallTimeTests(TestCase):
    def test_any_time_accepted_and_past_time_today_rejected(self):
        from datetime import datetime as dt

        from adminpanel.api.v1.contact_views import IST

        view = ContactMessageSubmitView()
        today_ist = timezone.now().astimezone(IST).date()
        ok = view.post(_request(_payload(preferred_date=(today_ist + timedelta(days=1)).isoformat(), preferred_time="07:05"), ip="10.9.9.1"))
        self.assertEqual(ok.status_code, 201)
        past = (timezone.now().astimezone(IST) - timedelta(minutes=30)).replace(tzinfo=None)
        rejected = view.post(_request(_payload(preferred_date=past.date().isoformat(), preferred_time=past.strftime("%H:%M")), ip="10.9.9.2"))
        self.assertEqual(rejected.status_code, 400)
