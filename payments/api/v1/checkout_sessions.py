import json
import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.http import HttpResponseBadRequest, JsonResponse
from django.utils import timezone
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator

from payments.models import CheckoutSession, CustomerInfo, MerchantInfo, OrderInfo
from payments.api.v1.generate_order import _get_auth_token_from_request
from payments.auth import get_merchant_id_from_token, merchant_order_restriction


CHECKOUT_SESSION_TTL_SECONDS = 10 * 60
TEST_MODE_KEY = "_escrosafe_test_mode"
TEST_STATUS_KEY = "_escrosafe_test_status"
TEST_TRANSACTION_KEY = "_escrosafe_test_transaction_id"
TEST_UPDATED_AT_KEY = "_escrosafe_test_updated_at"


def _client_ip(request):
    forwarded_for = request.headers.get("X-Forwarded-For", "")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip()
    return request.META.get("REMOTE_ADDR")


def _checkout_url(session_id, base_url=None):
    base_url = base_url or getattr(settings, "SECUREPAY_CHECKOUT_BASE_URL", "http://localhost:5173/checkout")
    separator = "&" if "?" in base_url else "?"
    return f"{base_url}{separator}session_id={session_id}"


def _safe_dict(value):
    return value if isinstance(value, dict) else {}


def _is_test_session(session):
    return bool(session and _safe_dict(session.order_snapshot).get(TEST_MODE_KEY))


def _test_session_status(session):
    return str(_safe_dict(session.order_snapshot).get(TEST_STATUS_KEY) or "NOT_STARTED").upper()


def _validate_test_order(customer_snapshot, order_snapshot):
    """Validate the public SDK mapping without creating any financial records."""
    order_id = str(order_snapshot.get("order_id") or "").strip()
    amount_text = str(order_snapshot.get("amount") or "").strip()
    customer_phone = str(customer_snapshot.get("phone") or "").strip()
    if not order_id or not amount_text or not customer_phone:
        raise ValueError("order id, amount, and customer phone are required")
    try:
        amount = Decimal(amount_text)
    except (InvalidOperation, ValueError):
        raise ValueError("amount must be a valid number")
    if amount <= 0:
        raise ValueError("amount must be greater than zero")


def _is_pending_session_valid(session):
    return (
        session
        and session.status == CheckoutSession.STATUS_CREATED
        and session.created_at >= timezone.now() - timezone.timedelta(seconds=CHECKOUT_SESSION_TTL_SECONDS)
    )


REUSABLE_SESSION_STATUSES = (
    CheckoutSession.STATUS_CREATED,
    CheckoutSession.STATUS_CONFIRMED,
    CheckoutSession.STATUS_PAYMENT_STARTED,
)


def _is_reusable_session(session):
    """A live, unpaid session for the same order that a repeat request can reuse.

    Starting the QR moves a session from created to confirmed/payment_started, so
    matching only "created" made a second click or the pre-warm create a second
    session and a second (slow) Omniware QR call for the same order.
    """
    if not session or session.status not in REUSABLE_SESSION_STATUSES:
        return False
    if session.created_at < timezone.now() - timezone.timedelta(seconds=CHECKOUT_SESSION_TTL_SECONDS):
        return False
    return not session.payment_attempts.filter(status="SUCCESS").exists()


def _expire_stale_session(session):
    if session and session.status == CheckoutSession.STATUS_CREATED:
        session.status = "expired"
        session.save(update_fields=["status", "updated_at"])


def _ensure_merchant_order(merchant, customer_snapshot, order_snapshot):
    """Create the dashboard order as soon as a checkout session is started."""
    order_id = str(order_snapshot.get("order_id") or "").strip()
    amount_text = str(order_snapshot.get("amount") or "").strip()
    customer_phone = str(customer_snapshot.get("phone") or "").strip()

    if not order_id or not amount_text or not customer_phone:
        raise ValueError("order id, amount, and customer phone are required")

    try:
        amount = Decimal(amount_text)
    except (InvalidOperation, ValueError):
        raise ValueError("amount must be a valid number")

    if amount <= 0:
        raise ValueError("amount must be greater than zero")

    customer_address_snapshot = str(customer_snapshot.get('address') or '').strip()
    if not re.search(r'\b\d{6}\b', customer_address_snapshot):
        raise ValueError('customer address must include the 6-digit delivery pincode')

    customer, created = CustomerInfo.objects.get_or_create(
        customer_phone=customer_phone,
        defaults={
            "customer_name": str(customer_snapshot.get("name") or "")[:100],
            "customer_email": str(customer_snapshot.get("email") or ""),
            'customer_address': customer_address_snapshot,
        },
    )
    if not created:
        changed_fields = []
        customer_name = str(customer_snapshot.get("name") or "")[:100]
        customer_email = str(customer_snapshot.get("email") or "")
        customer_address = customer_address_snapshot
        if customer_name and customer.customer_name != customer_name:
            customer.customer_name = customer_name
            changed_fields.append("customer_name")
        if customer_email and customer.customer_email != customer_email:
            customer.customer_email = customer_email
            changed_fields.append("customer_email")
        if customer_address and customer.customer_address != customer_address:
            customer.customer_address = customer_address
            changed_fields.append("customer_address")
        if changed_fields:
            customer.save(update_fields=changed_fields)

    OrderInfo.objects.get_or_create(
        merchant=merchant,
        merchant_order_id=order_id,
        defaults={
            "order_amount": amount,
            "order_currency": str(order_snapshot.get("currency") or "INR")[:10].upper(),
            "order_status": "pending",
            "payment_state": "CREATED",
            "customer_info": customer,
            "payment_provider": "securepay",
        },
    )


@method_decorator(csrf_exempt, name="dispatch")
class CheckoutSessionView(View):
    """Create the immutable customer/order snapshot sent by button.js."""

    def get(self, request, *args, **kwargs):
        merchant_id = get_merchant_id_from_token(_get_auth_token_from_request(request))
        if merchant_id is None:
            return JsonResponse({"error": "Invalid or expired merchant token"}, status=401)

        sessions = CheckoutSession.objects.filter(merchant_id=merchant_id)[:20]
        return JsonResponse({
            "results": [
                {
                    "session_id": session.session_id,
                    "status": session.status,
                    "test_mode": _is_test_session(session),
                    "test_status": _test_session_status(session) if _is_test_session(session) else None,
                    "customer_snapshot": session.customer_snapshot,
                    "order_snapshot": session.order_snapshot,
                    "page_snapshot": session.page_snapshot,
                    "source_origin": session.source_origin,
                    "source_url": session.source_url,
                    "created_at": session.created_at.isoformat(),
                }
                for session in sessions
            ]
        })

    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        merchant_key = str(payload.get("merchant_key") or payload.get("merchantKey") or "").strip()
        if not merchant_key:
            return JsonResponse({"ok": False, "error": "merchant_key is required"}, status=400)

        merchant = MerchantInfo.objects.filter(merchant_key=merchant_key).first()
        if not merchant:
            return JsonResponse({"ok": False, "error": "invalid merchant_key"}, status=401)

        test_mode = payload.get("test_mode") is True or str(payload.get("test_mode") or "").lower() == "true"
        if not test_mode:
            restriction = merchant_order_restriction(merchant)
            if restriction:
                return JsonResponse({"ok": False, **restriction}, status=403)

        customer_snapshot = _safe_dict(payload.get("customer"))
        order_snapshot = dict(_safe_dict(payload.get("order")))
        page_snapshot = _safe_dict(payload.get("page"))
        # Custom sites usually have their own PIN code field, outside the address box.
        pincode = str(customer_snapshot.get("pincode") or "").strip()
        address = str(customer_snapshot.get("address") or "").strip()
        if address and re.fullmatch(r"\d{6}", pincode) and pincode not in address:
            customer_snapshot = {**customer_snapshot, "address": f"{address} - {pincode}"}
        source_origin = str(payload.get("source_origin") or payload.get("sourceOrigin") or "")[:255]
        source_url = str(payload.get("source_url") or payload.get("sourceUrl") or "")
        order_id = str(order_snapshot.get("order_id") or "").strip()

        try:
            if test_mode:
                _validate_test_order(customer_snapshot, order_snapshot)
                order_snapshot[TEST_MODE_KEY] = True
                order_snapshot[TEST_STATUS_KEY] = "NOT_STARTED"
            else:
                with transaction.atomic():
                    _ensure_merchant_order(merchant, customer_snapshot, order_snapshot)
        except ValueError as error:
            return JsonResponse({"ok": False, "error": str(error)}, status=400)

        existing_session = None
        if order_id:
            candidates = CheckoutSession.objects.filter(
                merchant=merchant,
                status__in=REUSABLE_SESSION_STATUSES,
                source_url=source_url,
                order_snapshot__order_id=order_id,
            )
            existing_session = next(
                (
                    candidate
                    for candidate in candidates.order_by("-created_at")[:10]
                    if _is_test_session(candidate) == test_mode
                ),
                None,
            )

        if _is_reusable_session(existing_session):
            session = existing_session
            session.customer_snapshot = customer_snapshot
            session.order_snapshot = order_snapshot
            session.page_snapshot = page_snapshot
            session.source_origin = source_origin
            session.source_url = source_url
            session.customer_user_agent = request.headers.get("User-Agent", "")
            session.customer_ip = _client_ip(request)
            session.save(update_fields=[
                "customer_snapshot",
                "order_snapshot",
                "page_snapshot",
                "source_origin",
                "source_url",
                "customer_user_agent",
                "customer_ip",
                "updated_at",
            ])
        else:
            _expire_stale_session(existing_session)
            session = CheckoutSession.objects.create(
                merchant=merchant,
                merchant_key=merchant_key,
                customer_snapshot=customer_snapshot,
                order_snapshot=order_snapshot,
                page_snapshot=page_snapshot,
                source_origin=source_origin,
                source_url=source_url,
                customer_user_agent=request.headers.get("User-Agent", ""),
                customer_ip=_client_ip(request),
            )

        if not test_mode:
            # The buyer just clicked "Pay with EscroSafe" with the order already
            # filled in: start the QR now so it is ready when the page loads.
            from payments.api.v1.omniware import prefetch_payment_intent

            prefetch_payment_intent(request, session.session_id)

        return JsonResponse(
            {
                "ok": True,
                "session_id": session.session_id,
                "checkout_url": _checkout_url(session.session_id, str(payload.get("checkout_base_url") or "").strip() or None),
                "reused": session == existing_session,
                "test_mode": test_mode,
            },
            status=201,
        )


@method_decorator(csrf_exempt, name="dispatch")
class CheckoutSessionDetailView(View):
    """Public customer-facing checkout session read/decision endpoint."""

    def get(self, request, session_id, *args, **kwargs):
        session = CheckoutSession.objects.filter(session_id=session_id).select_related("merchant").first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        if session.status == CheckoutSession.STATUS_CREATED and not _is_pending_session_valid(session):
            _expire_stale_session(session)
            return JsonResponse({"ok": False, "error": "checkout session expired"}, status=410)

        return JsonResponse({
            "ok": True,
            "session_id": session.session_id,
            "status": session.status,
            "test_mode": _is_test_session(session),
            "test_status": _test_session_status(session) if _is_test_session(session) else None,
            "merchant": {
                "name": session.merchant.merchant_name,
                "email": session.merchant.merchant_email,
            },
            "customer_snapshot": session.customer_snapshot,
            "order_snapshot": session.order_snapshot,
            "page_snapshot": session.page_snapshot,
            "source_url": session.source_url,
            "created_at": session.created_at.isoformat(),
        })

    def post(self, request, session_id, *args, **kwargs):
        try:
            payload = json.loads(request.body.decode("utf-8")) if request.body else {}
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        session = CheckoutSession.objects.filter(session_id=session_id).first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        if session.status == CheckoutSession.STATUS_CREATED and not _is_pending_session_valid(session):
            _expire_stale_session(session)
            return JsonResponse({"ok": False, "error": "checkout session expired"}, status=410)

        action = str(payload.get("action") or "").strip().lower()
        if action == "confirm":
            session.status = CheckoutSession.STATUS_CONFIRMED
        elif action == "reject":
            session.status = CheckoutSession.STATUS_CANCELLED
        else:
            return JsonResponse({"ok": False, "error": "action must be confirm or reject"}, status=400)

        session.save(update_fields=["status", "updated_at"])
        if session.status == CheckoutSession.STATUS_CONFIRMED and not _is_test_session(session):
            # Warm the QR now so it is usually ready by the time the page loads.
            from payments.api.v1.omniware import prefetch_payment_intent

            prefetch_payment_intent(request, session.session_id)
        checkout_base_url = str(payload.get("checkout_base_url") or "").strip()
        payment_url = _checkout_url(session.session_id, checkout_base_url or None)
        payment_url = f"{payment_url}&payment_ready=1" if "?" in payment_url else f"{payment_url}?payment_ready=1"
        return JsonResponse({
            "ok": True,
            "session_id": session.session_id,
            "status": session.status,
            "source_url": session.source_url,
            "payment_url": payment_url,
        })


@method_decorator(csrf_exempt, name="dispatch")
class CheckoutSessionTestOutcomeView(View):
    """Record a simulated result for an explicit SDK test session only."""

    OUTCOMES = {
        "success": "SUCCESS",
        "failed": "FAILED",
        "cancelled": "CANCELLED",
    }

    def post(self, request, session_id, *args, **kwargs):
        try:
            payload = json.loads(request.body.decode("utf-8")) if request.body else {}
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        session = CheckoutSession.objects.filter(session_id=session_id).first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        if not _is_test_session(session):
            return JsonResponse({"ok": False, "error": "this is not a test session"}, status=409)
        if session.status == CheckoutSession.STATUS_CREATED and not _is_pending_session_valid(session):
            _expire_stale_session(session)
            return JsonResponse({"ok": False, "error": "checkout session expired"}, status=410)

        outcome = str(payload.get("outcome") or "").strip().lower()
        status = self.OUTCOMES.get(outcome)
        if not status:
            return JsonResponse({"ok": False, "error": "outcome must be success, failed, or cancelled"}, status=400)

        snapshot = dict(_safe_dict(session.order_snapshot))
        snapshot[TEST_STATUS_KEY] = status
        snapshot[TEST_TRANSACTION_KEY] = f"TEST-{timezone.now().strftime('%Y%m%d%H%M%S%f')}"
        snapshot[TEST_UPDATED_AT_KEY] = timezone.now().isoformat()
        session.order_snapshot = snapshot
        session.status = CheckoutSession.STATUS_PAYMENT_STARTED
        session.save(update_fields=["order_snapshot", "status", "updated_at"])
        if status == "SUCCESS":
            # Simulator-only dashboard row: no money moves (no attempt, no
            # provider call). Best-effort — a snapshot missing phone/pincode
            # still records the SUCCESS outcome above without a dashboard row.
            try:
                _ensure_merchant_order(
                    session.merchant,
                    _safe_dict(session.customer_snapshot),
                    snapshot,
                )
            except ValueError:
                pass
        return JsonResponse({
            "ok": True,
            "test_mode": True,
            "status": status,
            "session_id": session.session_id,
            "order_id": str(snapshot.get("order_id") or ""),
            "transaction_id": snapshot[TEST_TRANSACTION_KEY],
            "return_url": session.source_url,
        })
