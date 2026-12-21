"""Public "Get in touch" form (customer page) and the owner-only inbox for it.

ContactMessageSubmitView is public (no login) because shoppers are not
logged in. It validates input, drops obvious bots (honeypot field) and limits
each IP to a few messages per hour. The other views need an admin session
with the contact_messages.manage permission (owner only by default).
"""

import logging
import os
import re
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView, Response, status

from adminpanel.mailer import send_email
from adminpanel.models import ContactMessage, ContactReply
from adminpanel.permissions import AdminAPIView

MAX_MESSAGES_PER_IP_PER_HOUR = 5
MAX_NAME_LENGTH = 120
MAX_ORDER_ID_LENGTH = 64
MAX_TOPIC_LENGTH = 80
MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024
ATTACHMENT_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_MESSAGE_LENGTH = 2000
VALID_STATUSES = {choice[0] for choice in ContactMessage.STATUS_CHOICES}
VALID_SOURCES = {choice[0] for choice in ContactMessage.SOURCE_CHOICES}
VALID_KINDS = {choice[0] for choice in ContactMessage.KIND_CHOICES}
VALID_CALL_STATUSES = {choice[0] for choice in ContactMessage.CALL_STATUS_CHOICES}
VALID_SLOTS = {choice[0] for choice in ContactMessage.SLOT_CHOICES}
PHONE_PATTERN = re.compile(r"^\+?[0-9][0-9 \-]{7,17}$")
MAX_CALL_BOOKING_DAYS_AHEAD = 30
CALL_DURATION_MINUTES = 30
IST = dt_timezone(timedelta(hours=5, minutes=30), "IST")
logger = logging.getLogger(__name__)


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def _serialize(message):
    return {
        "id": message.id,
        "source": message.source,
        "topic": message.topic,
        "name": message.name,
        "email": message.email,
        "order_id": message.order_id,
        "message": message.message,
        "status": message.status,
        "status_label": message.get_status_display(),
        "internal_note": message.internal_note,
        "handled_by": message.handled_by.username if message.handled_by else "",
        "handled_at": message.handled_at,
        "created_at": message.created_at,
        "attachment_url": message.attachment.url if message.attachment else "",
        "kind": message.kind,
        "phone": message.phone,
        "business_name": message.business_name,
        "preferred_date": message.preferred_date,
        "preferred_slot": message.preferred_slot,
        "preferred_slot_label": message.get_preferred_slot_display(),
        "preferred_time": message.preferred_time.strftime("%H:%M") if message.preferred_time else "",
        "call_status": message.call_status,
        "call_status_label": message.get_call_status_display(),
        "call_at": message.call_at,
        "meet_link": message.meet_link,
        "replies": [
            {
                "id": reply.id,
                "subject": reply.subject,
                "body": reply.body,
                "sent_by": reply.sent_by.username if reply.sent_by else "",
                "sent_at": reply.sent_at,
            }
            for reply in message.replies.select_related("sent_by")[:10]
        ],
    }


def _validate_call_request(data):
    """Return (error, fields) for the extra inputs of a "Book a call" request."""
    business_name = str(data.get("business_name") or "").strip()
    phone = str(data.get("phone") or "").strip()
    raw_time = str(data.get("preferred_time") or "").strip()
    raw_date = str(data.get("preferred_date") or "").strip()

    if not business_name:
        return "Business name is required.", {}
    if len(business_name) > 160:
        return "Business name is too long.", {}
    if not PHONE_PATTERN.match(phone):
        return "Enter a valid phone number.", {}
    try:
        preferred_date = date.fromisoformat(raw_date)
    except ValueError:
        return "Pick a date for the call.", {}
    try:
        preferred_time = datetime.strptime(raw_time, "%H:%M").time()
    except ValueError:
        return "Pick a time for the call.", {}
    # Dates and times are India time (the merchants' time), whatever the server clock says.
    now_ist = timezone.now().astimezone(IST)
    today = now_ist.date()
    if preferred_date > today + timedelta(days=MAX_CALL_BOOKING_DAYS_AHEAD):
        return f"Pick a date within the next {MAX_CALL_BOOKING_DAYS_AHEAD} days.", {}
    if datetime.combine(preferred_date, preferred_time).replace(tzinfo=IST) <= now_ist:
        return "Pick a date and time in the future.", {}

    return None, {
        "kind": ContactMessage.KIND_CALL,
        "call_status": ContactMessage.CALL_REQUESTED,
        "business_name": business_name,
        "phone": phone,
        "preferred_date": preferred_date,
        "preferred_time": preferred_time,
    }


def _notify_new_call_request(message):
    """Email the team about a new call request. Never fails the request itself."""
    recipient = str(getattr(settings, "CALL_REQUEST_NOTIFY_EMAIL", "") or "").strip()
    if not recipient:
        return
    body = (
        f"New call request from {message.name} ({message.business_name}).\n\n"
        f"Email: {message.email}\n"
        f"Phone: {message.phone}\n"
        f"Preferred: {message.preferred_date} at {message.preferred_time.strftime('%I:%M %p')} IST\n\n"
        f"Note: {message.message or '-'}\n\n"
        "Open the admin app > Merchant queries > Call requests to confirm the slot."
    )
    try:
        send_email(recipient, f"New call request: {message.business_name}", body)
    except Exception:
        logger.exception("Failed to send call request alert for message_id=%s", message.id)


class ContactMessageSubmitView(APIView):
    """POST /adminpanel/contact/ - store a message from the public form."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        data = request.data

        # Honeypot: real visitors never see or fill this hidden field.
        if str(data.get("website") or "").strip():
            return Response({"ok": True}, status=status.HTTP_201_CREATED)

        name = str(data.get("name") or "").strip()
        email = str(data.get("email") or "").strip()
        order_id = str(data.get("order_id") or "").strip()
        message = str(data.get("message") or "").strip()
        # "merchant" comes from the merchant site's landing-page form; anything else is a customer message.
        source = (
            ContactMessage.SOURCE_MERCHANT
            if str(data.get("source") or "").strip() == ContactMessage.SOURCE_MERCHANT
            else ContactMessage.SOURCE_CUSTOMER
        )
        topic = str(data.get("topic") or "").strip()[:MAX_TOPIC_LENGTH]
        is_call = str(data.get("kind") or "").strip() == ContactMessage.KIND_CALL
        call_fields = {}

        if is_call:
            error, call_fields = _validate_call_request(data)
            if error:
                return Response({"error": error}, status=status.HTTP_400_BAD_REQUEST)
            # Call requests only come from the merchant site; the message says what they want to discuss.
            source = ContactMessage.SOURCE_MERCHANT
            topic = "Call request"
            if not name or not email or not message:
                return Response(
                    {"error": "Name, email and what you would like to discuss are required."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif not name or not email or not message:
            return Response({"error": "Name, email and message are required."}, status=status.HTTP_400_BAD_REQUEST)
        if len(name) > MAX_NAME_LENGTH:
            return Response({"error": f"Name must be {MAX_NAME_LENGTH} characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        if len(order_id) > MAX_ORDER_ID_LENGTH:
            return Response({"error": "Order ID is too long."}, status=status.HTTP_400_BAD_REQUEST)
        if len(message) > MAX_MESSAGE_LENGTH:
            return Response({"error": f"Message must be {MAX_MESSAGE_LENGTH} characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            validate_email(email)
        except ValidationError:
            return Response({"error": "Enter a valid email address."}, status=status.HTTP_400_BAD_REQUEST)
        attachment = request.FILES.get("attachment") if hasattr(request, "FILES") else None
        if attachment:
            extension = os.path.splitext(attachment.name or "")[1].lower()
            if extension not in ATTACHMENT_EXTENSIONS:
                return Response({"error": "Attach a JPG, JPEG, PNG or WebP photo."}, status=status.HTTP_400_BAD_REQUEST)
            if attachment.size > MAX_ATTACHMENT_BYTES:
                return Response({"error": "The photo must be 5 MB or smaller."}, status=status.HTTP_400_BAD_REQUEST)

        ip_address = _client_ip(request)
        if ip_address:
            recent = ContactMessage.objects.filter(
                ip_address=ip_address,
                created_at__gte=timezone.now() - timedelta(hours=1),
            ).count()
            if recent >= MAX_MESSAGES_PER_IP_PER_HOUR:
                return Response(
                    {"error": "Too many messages sent. Please try again in a little while."},
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )

        created = ContactMessage.objects.create(
            source=source,
            topic=topic,
            name=name,
            email=email,
            order_id=order_id,
            message=message,
            ip_address=ip_address,
            user_agent=str(request.META.get("HTTP_USER_AGENT", ""))[:300],
            attachment=attachment,
            **call_fields,
        )
        if is_call:
            _notify_new_call_request(created)
        return Response({"ok": True}, status=status.HTTP_201_CREATED)


class AdminContactMessageListView(AdminAPIView):
    """GET /adminpanel/contact-messages/ - paginated inbox with status counts."""

    required_permission = "contact_messages.manage"

    def get(self, request):
        try:
            limit = min(max(int(request.GET.get("limit", 25)), 1), 200)
        except ValueError:
            limit = 25
        try:
            page = max(int(request.GET.get("page", 1)), 1)
        except ValueError:
            page = 1

        status_filter = (request.GET.get("status") or "").strip()
        q = (request.GET.get("q") or "").strip()
        # The Messages page lists customer messages and the Merchant queries page lists merchant ones.
        # Without a source the customer inbox is returned, as before.
        source_filter = (request.GET.get("source") or "").strip()
        if source_filter not in VALID_SOURCES:
            source_filter = ContactMessage.SOURCE_CUSTOMER

        # Call requests have their own tab, so they are kept out of the message lists unless asked for.
        kind_filter = (request.GET.get("kind") or "").strip()
        if kind_filter not in VALID_KINDS:
            kind_filter = ContactMessage.KIND_MESSAGE
        is_call_list = kind_filter == ContactMessage.KIND_CALL
        valid_statuses = VALID_CALL_STATUSES if is_call_list else VALID_STATUSES
        status_field = "call_status" if is_call_list else "status"

        qs = ContactMessage.objects.select_related("handled_by").filter(source=source_filter, kind=kind_filter)
        if status_filter in valid_statuses:
            qs = qs.filter(**{status_field: status_filter})
        if q:
            qs = qs.filter(
                Q(name__icontains=q)
                | Q(email__icontains=q)
                | Q(order_id__icontains=q)
                | Q(message__icontains=q)
                | Q(topic__icontains=q)
                | Q(business_name__icontains=q)
                | Q(phone__icontains=q)
            )

        total = qs.count()
        total_pages = max(1, (total + limit - 1) // limit)
        start = (page - 1) * limit

        counts = {value: 0 for value in valid_statuses}
        for row in (
            ContactMessage.objects.filter(source=source_filter, kind=kind_filter)
            .values(status_field)
            .annotate(total=Count("id"))
        ):
            counts[row[status_field]] = row["total"]

        return Response(
            {
                "results": [_serialize(message) for message in qs[start:start + limit]],
                "page": page,
                "total_pages": total_pages,
                "total": total,
                "counts": counts,
            }
        )


class AdminContactMessageDetailView(AdminAPIView):
    """PATCH /adminpanel/contact-messages/<id>/ - change status or internal note."""

    required_permission = "contact_messages.manage"

    def patch(self, request, message_id):
        try:
            message = ContactMessage.objects.select_related("handled_by").get(id=message_id)
        except ContactMessage.DoesNotExist:
            return Response({"error": "Message not found."}, status=status.HTTP_404_NOT_FOUND)

        changed = False
        if "status" in request.data:
            new_status = str(request.data.get("status") or "").strip()
            if new_status not in VALID_STATUSES:
                return Response({"error": "Invalid status."}, status=status.HTTP_400_BAD_REQUEST)
            message.status = new_status
            changed = True
        if "call_status" in request.data:
            new_call_status = str(request.data.get("call_status") or "").strip()
            if message.kind != ContactMessage.KIND_CALL or new_call_status not in VALID_CALL_STATUSES:
                return Response({"error": "Invalid call status."}, status=status.HTTP_400_BAD_REQUEST)
            message.call_status = new_call_status
            changed = True
        if "internal_note" in request.data:
            message.internal_note = str(request.data.get("internal_note") or "").strip()[:2000]
            changed = True

        if changed:
            message.handled_by = request.admin_user
            message.handled_at = timezone.now()
            message.save()
        return Response(_serialize(message))


class AdminContactMessageReplyView(AdminAPIView):
    """POST /adminpanel/contact-messages/<id>/reply/ - email a reply to the sender.

    The email is sent by the server from DEFAULT_FROM_EMAIL (set it, plus the
    EMAIL_* settings, to your support mailbox), not from the admin's own
    mail account. Every reply is stored so the inbox shows what was sent.
    """

    required_permission = "contact_messages.manage"

    def post(self, request, message_id):
        try:
            message = ContactMessage.objects.get(id=message_id)
        except ContactMessage.DoesNotExist:
            return Response({"error": "Message not found."}, status=status.HTTP_404_NOT_FOUND)

        subject = str(request.data.get("subject") or "").strip()
        body = str(request.data.get("body") or "").strip()
        if not subject or not body:
            return Response({"error": "Subject and reply text are required."}, status=status.HTTP_400_BAD_REQUEST)
        if len(subject) > 200 or "\n" in subject or "\r" in subject:
            return Response({"error": "Subject must be a single line of 200 characters or fewer."}, status=status.HTTP_400_BAD_REQUEST)
        if len(body) > MAX_MESSAGE_LENGTH * 2:
            return Response({"error": "Reply is too long."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=getattr(settings, "DEFAULT_FROM_EMAIL", None),
                recipient_list=[message.email],
                fail_silently=False,
            )
        except Exception:
            logger.exception("Failed to send contact reply for message_id=%s", message.id)
            return Response(
                {"error": "The email could not be sent. Check the email settings and try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        ContactReply.objects.create(message=message, subject=subject, body=body, sent_by=request.admin_user)
        if message.status == ContactMessage.STATUS_NEW:
            message.status = ContactMessage.STATUS_IN_PROGRESS
        message.handled_by = request.admin_user
        message.handled_at = timezone.now()
        message.save()
        return Response(_serialize(message))


def _build_call_ics(message, start_utc, end_utc):
    """Minimal calendar invite (.ics) so the merchant can add the call to their calendar."""
    stamp = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//EscroSafe//Call//EN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:call-{message.id}@escrosafe",
        f"DTSTAMP:{timezone.now().strftime(stamp)}",
        f"DTSTART:{start_utc.strftime(stamp)}",
        f"DTEND:{end_utc.strftime(stamp)}",
        "SUMMARY:Call with EscroSafe",
    ]
    if message.meet_link:
        lines.append(f"DESCRIPTION:Join: {message.meet_link}")
        lines.append(f"LOCATION:{message.meet_link}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


class AdminContactCallConfirmView(AdminAPIView):
    """POST /adminpanel/contact-messages/<id>/confirm-call/ - fix the call time and email the merchant.

    Body: call_at ("YYYY-MM-DDTHH:MM", India time), meet_link (optional link or text such as
    "We will call you on +91..."), note (optional line added to the email).
    """

    required_permission = "contact_messages.manage"

    def post(self, request, message_id):
        try:
            message = ContactMessage.objects.get(id=message_id, kind=ContactMessage.KIND_CALL)
        except ContactMessage.DoesNotExist:
            return Response({"error": "Call request not found."}, status=status.HTTP_404_NOT_FOUND)
        if message.call_status in (ContactMessage.CALL_COMPLETED, ContactMessage.CALL_NO_SHOW):
            return Response({"error": "This call is already finished."}, status=status.HTTP_400_BAD_REQUEST)

        raw_call_at = str(request.data.get("call_at") or "").strip()
        meet_link = str(request.data.get("meet_link") or "").strip()[:300]
        note = str(request.data.get("note") or "").strip()[:1000]
        try:
            call_at = datetime.fromisoformat(raw_call_at).replace(tzinfo=IST)
        except ValueError:
            return Response({"error": "Pick the call date and time."}, status=status.HTTP_400_BAD_REQUEST)
        if call_at <= timezone.now():
            return Response({"error": "The call time must be in the future."}, status=status.HTTP_400_BAD_REQUEST)

        message.call_at = call_at
        message.meet_link = meet_link
        message.call_status = ContactMessage.CALL_CONFIRMED
        when_text = call_at.strftime("%A, %d %B %Y at %I:%M %p") + " IST"
        lines = [
            f"Hi {message.name},",
            "",
            f"Your call with EscroSafe is confirmed for {when_text} ({CALL_DURATION_MINUTES} minutes).",
        ]
        if meet_link:
            lines += ["", f"How to join: {meet_link}"]
        if note:
            lines += ["", note]
        lines += ["", "If this time does not work, just reply to this email and we will find another.", "", "Team EscroSafe"]
        subject = "Your EscroSafe call is confirmed"
        body = "\n".join(lines)

        start_utc = call_at.astimezone(dt_timezone.utc)
        ics = _build_call_ics(message, start_utc, start_utc + timedelta(minutes=CALL_DURATION_MINUTES))
        try:
            send_email(message.email, subject, body, attachments=[("escrosafe-call.ics", ics, "text/calendar")])
        except Exception:
            logger.exception("Failed to send call confirmation for message_id=%s", message.id)
            return Response(
                {"error": "The email could not be sent. Check the email settings and try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        message.handled_by = request.admin_user
        message.handled_at = timezone.now()
        message.save()
        ContactReply.objects.create(message=message, subject=subject, body=body, sent_by=request.admin_user)
        return Response(_serialize(message))
