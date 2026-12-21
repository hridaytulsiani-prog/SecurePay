import hashlib
import json
import logging
import threading
import uuid
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from payments.adapters.omniware import OmniwareError, build_payment_request_form, create_payment_intent, generate_hash, get_payment_status, verify_response_hash
from payments.api.v1.checkout_sessions import (
    TEST_TRANSACTION_KEY,
    _is_pending_session_valid,
    _is_test_session,
    _test_session_status,
)
from payments.models import (
    CheckoutSession,
    OrderInfo,
    PaymentAttempt,
    PaymentEvent,
    PaymentLedgerEntry,
    SettlementRecord,
)
from payments.services.order_paid_notify import notify_order_placed
from payments.services.payment_lifecycle import transition_payment_state
from payments.services.shopify_flow import notify_order_paid
from payments.services.shopify_return import store_products_url


logger = logging.getLogger(__name__)


SUCCESS_CODES = {"0", "0000"}
# 1030 observed live as a transient "TRANSACTION-INCOMPLETE": the same
# provider order returned SUCCESS/captured on the next status read, so it
# must stay PENDING (retryable) and never be recorded FAILED.
PENDING_CODES = {"1006", "1088", "1030"}
CANCELLED_CODES = {"1043"}


def _json_payload(request):
    try:
        return json.loads(request.body.decode("utf-8")) if request.body else {}
    except (UnicodeDecodeError, ValueError):
        return {}


def _find_order(session):
    order_id = str(session.order_snapshot.get("order_id") or "").strip()
    return OrderInfo.objects.filter(merchant=session.merchant, merchant_order_id=order_id).first()


def _provider_order_id(order):
    prefix = "ESP"
    return f"{prefix}{order.pk}{uuid.uuid4().hex[:16]}"[:30]


def _amount(value):
    return str(Decimal(str(value)).quantize(Decimal("0.01")))


def _frontend_return_url(request, session):
    configured = getattr(settings, "SECUREPAY_CHECKOUT_BASE_URL", "http://localhost:5173/checkout")
    root = configured.split("?", 1)[0].rstrip("/")
    return f"{root}/payment-result?session_id={session.session_id}"


def _payment_payload(request, attempt):
    # Field names follow guide section 2.2 (v2/paymentrequest): the address
    # field is address_line_1, and split_enforce_strict='n' keeps settlement
    # flowing until we start sending per-transaction split info.
    #
    # Omniware's current flow (Rohith N. mail): the payment result arrives
    # ONLY on the server-to-server Payment Callback URL configured in the
    # Omniware dashboard (our webhooks/omniware/payment/ endpoint). The
    # browser return_url is therefore kept separate -- it points at the
    # frontend result page, never at the webhook. Do not merge them back.
    session = attempt.checkout_session
    customer = session.customer_snapshot
    browser_return_url = _frontend_return_url(request, session)
    # Intent flow runs on LIVE only, per Omniware's mail. Force LIVE for the
    # real provider so a stale OMNIWARE_MODE=TEST env can never leak a test
    # flag into a real money request.
    mode = getattr(settings, "OMNIWARE_MODE", "LIVE") or "LIVE"
    if attempt.provider == "omniware":
        mode = "LIVE"
    return {
        "order_id": attempt.provider_order_id,
        "amount": _amount(attempt.order.order_amount),
        "currency": attempt.order.order_currency or "INR",
        "description": f"EscroSafe order {attempt.order.merchant_order_id}"[:255],
        "name": str(customer.get("name") or attempt.order.customer_info.customer_name),
        "email": str(customer.get("email") or attempt.order.customer_info.customer_email),
        "phone": str(customer.get("phone") or attempt.order.customer_info.customer_phone),
        "address_line_1": str(customer.get("address") or attempt.order.customer_info.customer_address),
        "city": str(customer.get("city") or "NA"),
        "state": str(customer.get("state") or "NA"),
        "country": str(customer.get("country") or "IND"),
        "zip_code": str(customer.get("pincode") or customer.get("zip_code") or "000000"),
        "return_url": browser_return_url,
        "return_url_failure": browser_return_url,
        "return_url_cancel": browser_return_url,
        "mode": mode,
        "payment_options": getattr(settings, "OMNIWARE_PAYMENT_OPTIONS", "upi,cc,nb,w,atm,dp"),
        "split_enforce_strict": "n",
    }


def _checkout_response(attempt, reused=False):
    response = attempt.response_payload if isinstance(attempt.response_payload, dict) else {}
    form_fields = response.get("payment_form_fields")
    return {
        "ok": True,
        "attempt_id": attempt.id,
        "payment_mode": "HOSTED_FORM",
        "qr_image_url": str(
            response.get("qr_image_url")
            or response.get("qrImageUrl")
            or response.get("qr_code")
            or response.get("qrCode")
            or ""
        ),
        "qr_payload": str(response.get("qr_payload") or response.get("upi_intent") or response.get("upiIntent") or ""),
        "payment_url": attempt.checkout_url or "",
        "payment_form_url": str(response.get("payment_form_url") or ""),
        "payment_form_fields": dict(form_fields) if isinstance(form_fields, dict) else {},
        "mock": attempt.provider == "mock_omniware",
        "mock_control_url": attempt.checkout_url if attempt.provider == "mock_omniware" else "",
        "expires_at": attempt.expires_at.isoformat() if attempt.expires_at else None,
        "reused": reused,
    }


def _status_from_callback(payload):
    # response_code may arrive as int 0 (falsy!); `or ""` would erase it.
    raw_code = payload.get("response_code", payload.get("responseCode", ""))
    code = str(raw_code if raw_code is not None else "").strip()
    status_text = str(payload.get("status") or "").upper()
    if code in SUCCESS_CODES or status_text in {"SUCCESS", "SUCCESSFUL", "PAID", "CAPTURED"}:
        return PaymentAttempt.STATUS_SUCCESS
    if code in PENDING_CODES or status_text in {"PENDING", "PROCESSING", "INITIATED"}:
        return PaymentAttempt.STATUS_PENDING
    if code in CANCELLED_CODES or status_text in {"CANCELLED", "CANCELED"}:
        return PaymentAttempt.STATUS_CANCELLED
    return PaymentAttempt.STATUS_FAILED


def process_omniware_callback(payload):
    salt = getattr(settings, "OMNIWARE_SALT", "")
    if not salt or not verify_response_hash(payload, salt):
        raise PermissionError("Invalid Omniware response hash")

    provider_order_id = str(payload.get("order_id") or payload.get("orderId") or "").strip()
    attempt = PaymentAttempt.objects.select_related("order", "checkout_session").filter(
        provider_order_id=provider_order_id
    ).first()
    if not attempt:
        raise LookupError("Unknown payment order")

    try:
        callback_amount = Decimal(str(payload.get("amount"))).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Invalid callback amount")
    if callback_amount != attempt.order.order_amount.quantize(Decimal("0.01")):
        raise ValueError("Callback amount does not match the order")
    currency = str(payload.get("currency") or "INR").upper()
    if currency != (attempt.order.order_currency or "INR").upper():
        raise ValueError("Callback currency does not match the order")

    canonical = "&".join(f"{key}={payload[key]}" for key in sorted(payload) if key != "hash")
    event_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    status = _status_from_callback(payload)

    try:
        with transaction.atomic():
            event = PaymentEvent.objects.create(
                provider="omniware",
                event_id=str(payload.get("transaction_id") or payload.get("transactionId") or ""),
                event_hash=event_hash,
                event_type="payment.callback",
                order=attempt.order,
                payload=payload,
                signature=str(payload.get("hash") or ""),
            )
            attempt.status = status
            attempt.provider_transaction_id = event.event_id
            attempt.response_code = str(payload.get("response_code") or "")
            attempt.response_message = str(payload.get("response_message") or payload.get("message") or "")
            attempt.payment_mode = str(payload.get("payment_mode") or "")
            attempt.payment_channel = str(payload.get("payment_channel") or "")
            attempt.response_payload = payload
            attempt.save()

            order = attempt.order
            if status == PaymentAttempt.STATUS_SUCCESS:
                if order.payment_state in {"", "CREATED", "PAYMENT_PENDING", "PAYMENT_FAILED"}:
                    if order.payment_state == "PAYMENT_FAILED":
                        transition_payment_state(order, "PAYMENT_PENDING", "omniware_callback", {"attempt_id": attempt.id}, event)
                    transition_payment_state(order, "PAYMENT_CAPTURED", "omniware_callback", {"attempt_id": attempt.id}, event)
                # Release chain starts here: hold the captured funds and open
                # the settlement record the sync job works on. Without this
                # the sync finds nothing and the payout is never tracked.
                if order.payment_state == "PAYMENT_CAPTURED":
                    transition_payment_state(order, "FUNDS_HELD", "omniware_callback", {"attempt_id": attempt.id}, event)
                    # Clock starts at actual delivery + 12h, not at payment:
                    # eligible_at stays empty until a delivery scan lands.
                    SettlementRecord.objects.get_or_create(
                        order=order,
                        defaults={
                            "provider": attempt.provider,
                            "gross_amount": order.order_amount,
                            "eligible_at": None,
                        },
                    )
                PaymentLedgerEntry.objects.get_or_create(
                    order=order,
                    entry_type=PaymentLedgerEntry.ENTRY_CAPTURED,
                    reference=f"omniware:{attempt.provider_order_id}",
                    defaults={"amount": order.order_amount, "currency": order.order_currency, "metadata": {"attempt_id": attempt.id}},
                )
                order.order_status = "paid"
                order.pa_order_id = attempt.provider_order_id
                order.pa_payment_id = attempt.provider_transaction_id
            elif status == PaymentAttempt.STATUS_PENDING:
                if order.payment_state in {"", "CREATED"}:
                    transition_payment_state(order, "PAYMENT_PENDING", "omniware_callback", {"attempt_id": attempt.id}, event)
                order.order_status = "pending"
            else:
                if order.payment_state in {"", "CREATED", "PAYMENT_PENDING"}:
                    transition_payment_state(order, "PAYMENT_FAILED", "omniware_callback", {"attempt_id": attempt.id}, event)
                order.order_status = "payment_cancelled" if status == PaymentAttempt.STATUS_CANCELLED else "payment_failed"
            order.payment_provider = "omniware"
            order.save(update_fields=["order_status", "pa_order_id", "pa_payment_id", "payment_provider"])
            event.status = PaymentEvent.STATUS_PROCESSED
            event.processed_at = timezone.now()
            event.save(update_fields=["status", "processed_at"])
            if status == PaymentAttempt.STATUS_SUCCESS:
                transaction.on_commit(lambda: notify_order_paid(attempt.checkout_session))
                transaction.on_commit(lambda: notify_order_placed(order, attempt.checkout_session))
    except IntegrityError:
        return attempt, True
    return attempt, False


@method_decorator(csrf_exempt, name="dispatch")
class CheckoutSessionPaymentView(View):
    def post(self, request, session_id):
        # One QR request per session at a time. The background prefetch and the
        # page's own request can arrive together; the second one waits here and
        # then reuses the live attempt instead of minting a duplicate QR.
        with _intent_lock(session_id):
            return self._start_intent(request, session_id)

    def _start_intent(self, request, session_id):
        session = CheckoutSession.objects.select_related("merchant").filter(session_id=session_id).first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        allowed_statuses = {
            CheckoutSession.STATUS_CREATED,
            CheckoutSession.STATUS_CONFIRMED,
            CheckoutSession.STATUS_PAYMENT_STARTED,
        }
        if session.status not in allowed_statuses:
            return JsonResponse({"ok": False, "error": "confirm this checkout before starting payment"}, status=409)
        if session.status == CheckoutSession.STATUS_CREATED:
            if not _is_pending_session_valid(session):
                return JsonResponse({"ok": False, "error": "checkout session expired"}, status=410)
            session.status = CheckoutSession.STATUS_CONFIRMED
            session.save(update_fields=["status", "updated_at"])
        if _is_test_session(session):
            session.status = CheckoutSession.STATUS_PAYMENT_STARTED
            session.save(update_fields=["status", "updated_at"])
            return JsonResponse({
                "ok": True,
                "test_mode": True,
                "mock": True,
                "payment_mode": "TEST",
                "status": _test_session_status(session),
            })
        order = _find_order(session)
        if not order:
            return JsonResponse({"ok": False, "error": "order not found"}, status=404)

        if session.payment_attempts.filter(status=PaymentAttempt.STATUS_SUCCESS).exists():
            return JsonResponse({"ok": False, "error": "this order is already paid"}, status=409)

        active = session.payment_attempts.filter(status__in=[PaymentAttempt.STATUS_CREATED, PaymentAttempt.STATUS_PENDING], expires_at__gt=timezone.now()).first()
        if active:
            active_payload = active.response_payload if isinstance(active.response_payload, dict) else {}
            if active.checkout_url or active_payload.get("payment_form_url"):
                return JsonResponse(_checkout_response(active, reused=True))

        provider = getattr(settings, "PAYMENT_PROVIDER", "")
        if provider not in {"mock_omniware", "omniware"}:
            return JsonResponse({"ok": False, "error": "payment provider is not configured"}, status=503)
        attempt = PaymentAttempt.objects.create(
            order=order,
            checkout_session=session,
            provider=provider,
            provider_order_id=_provider_order_id(order),
            expires_at=timezone.now() + timezone.timedelta(minutes=10),
            status=PaymentAttempt.STATUS_PENDING,
        )
        payload = _payment_payload(request, attempt)
        attempt.request_payload = payload
        try:
            if provider == "mock_omniware":
                attempt.provider_uuid = uuid.uuid4().hex
                attempt.checkout_url = request.build_absolute_uri(reverse("mock-omniware-payment", args=[attempt.provider_uuid]))
                response_payload = {
                    "response_code": "0",
                    "payment_url": attempt.checkout_url,
                    "qr_payload": attempt.checkout_url,
                    "payment_mode": "UPI_QR",
                    "mock": True,
                }
            else:
                # Direct v2/paymentrequest: sign the form server-side and let the
                # buyer browser POST it. No server-to-server call here, so no
                # executepaymentrequesturl step; all paymodes render on that page.
                action_url, signed_fields = build_payment_request_form(payload)
                attempt.provider_uuid = ""
                attempt.checkout_url = ""
                response_payload = {
                    "payment_form_url": action_url,
                    "payment_form_fields": signed_fields,
                    "payment_mode": "HOSTED_FORM",
                }
        except OmniwareError as exc:
            attempt.status = PaymentAttempt.STATUS_FAILED
            attempt.response_message = str(exc)
            attempt.save()
            return JsonResponse({"ok": False, "error": str(exc)}, status=502)
        attempt.response_payload = response_payload
        attempt.save()
        session.status = CheckoutSession.STATUS_PAYMENT_STARTED
        session.save(update_fields=["status", "updated_at"])
        return JsonResponse(_checkout_response(attempt, reused=False))


_INTENT_LOCKS = {}
_INTENT_LOCKS_GUARD = threading.Lock()


def _intent_lock(session_id):
    with _INTENT_LOCKS_GUARD:
        lock = _INTENT_LOCKS.get(session_id)
        if lock is None:
            lock = _INTENT_LOCKS[session_id] = threading.Lock()
        return lock


def prefetch_payment_intent(request, session_id):
    """Start the UPI QR for a session in the background.

    Called the moment the buyer clicks "Pay via EscroSafe" (Shopify start or
    order confirm), so the QR is usually ready before the checkout page asks
    for it. The page's own payment-intent request then just reuses this
    attempt. Failures are only logged: the page retries on its own.
    """
    def run():
        try:
            CheckoutSessionPaymentIntentView().post(request, session_id)
        except Exception:
            logger.exception("QR prefetch failed for session %s", session_id)
        finally:
            connection.close()

    threading.Thread(target=run, name=f"qr-prefetch-{session_id}", daemon=True).start()



@method_decorator(csrf_exempt, name="dispatch")
class CheckoutSessionPaymentIntentView(View):
    """Per-order UPI intent / Scan-QR for a session.

    Same guards as the hosted-payment view. On success the buyer scans the
    returned QR (or opens the intent URL on mobile) instead of going to the
    hosted page. The returned QR image is present only once Omniware enables
    it for the merchant account -- callers fall back to the intent URL.
    """

    def post(self, request, session_id):
        session = CheckoutSession.objects.select_related("merchant").filter(session_id=session_id).first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        allowed_statuses = {
            CheckoutSession.STATUS_CREATED,
            CheckoutSession.STATUS_CONFIRMED,
            CheckoutSession.STATUS_PAYMENT_STARTED,
        }
        if session.status not in allowed_statuses:
            return JsonResponse({"ok": False, "error": "confirm this checkout before starting payment"}, status=409)
        if session.status == CheckoutSession.STATUS_CREATED:
            if not _is_pending_session_valid(session):
                return JsonResponse({"ok": False, "error": "checkout session expired"}, status=410)
            session.status = CheckoutSession.STATUS_CONFIRMED
            session.save(update_fields=["status", "updated_at"])
        if _is_test_session(session):
            return JsonResponse({"ok": False, "error": "test sessions use the simulator"}, status=409)
        order = _find_order(session)
        if not order:
            return JsonResponse({"ok": False, "error": "order not found"}, status=404)

        if session.payment_attempts.filter(status=PaymentAttempt.STATUS_SUCCESS).exists():
            return JsonResponse({"ok": False, "error": "this order is already paid"}, status=409)

        provider = getattr(settings, "PAYMENT_PROVIDER", "")
        if provider not in {"mock_omniware", "omniware"}:
            return JsonResponse({"ok": False, "error": "payment provider is not configured"}, status=503)

        # Reuse the live attempt instead of minting a new QR on every reload:
        # the buyer may already have paid the shown QR, and a new attempt
        # would leave this page watching a fresh PENDING row while the paid
        # one completes elsewhere.
        active = session.payment_attempts.filter(
            status__in=[PaymentAttempt.STATUS_CREATED, PaymentAttempt.STATUS_PENDING],
            expires_at__gt=timezone.now(),
        ).first()
        if active is not None:
            active_payload = active.response_payload if isinstance(active.response_payload, dict) else {}
            active_data = active_payload.get("data", {}) if isinstance(active_payload, dict) else {}
            if isinstance(active_data, dict) and (active_data.get("upi_intent_url") or active_data.get("qr_code")):
                return JsonResponse({
                    "ok": True,
                    "attempt_id": active.id,
                    "upi_intent_url": str(active_data.get("upi_intent_url") or ""),
                    "qr_code": str(active_data.get("qr_code") or ""),
                    "payment_request_id": str(active_data.get("payment_request_id") or ""),
                    "expires_at": active.expires_at.isoformat() if active.expires_at else None,
                    "reused": True,
                })

        attempt = PaymentAttempt.objects.create(
            order=order,
            checkout_session=session,
            provider=provider,
            provider_order_id=_provider_order_id(order),
            expires_at=timezone.now() + timezone.timedelta(minutes=10),
            status=PaymentAttempt.STATUS_PENDING,
        )
        payload = _payment_payload(request, attempt)
        attempt.request_payload = payload
        try:
            _sent, response_payload = create_payment_intent(payload)
        except OmniwareError as exc:
            attempt.status = PaymentAttempt.STATUS_FAILED
            attempt.response_message = str(exc)
            attempt.save()
            return JsonResponse({"ok": False, "error": str(exc)}, status=502)

        data = response_payload.get("data", {}) if isinstance(response_payload, dict) else {}
        if not isinstance(data, dict):
            data = {}
        upi_intent_url = str(data.get("upi_intent_url") or "")
        qr_code = str(data.get("qr_code") or "")
        logger.info(
            "Omniware intent answer: keys=%s has_intent=%s has_qr=%s",
            sorted(data.keys()), bool(upi_intent_url), bool(qr_code),
        )
        if not upi_intent_url and not qr_code:
            attempt.status = PaymentAttempt.STATUS_FAILED
            attempt.response_message = "Omniware did not return a UPI intent"
            attempt.save()
            return JsonResponse({"ok": False, "error": "Omniware did not return a UPI intent"}, status=502)

        attempt.provider_uuid = str(data.get("payment_request_id") or "")
        attempt.response_payload = response_payload
        attempt.save()
        session.status = CheckoutSession.STATUS_PAYMENT_STARTED
        session.save(update_fields=["status", "updated_at"])
        return JsonResponse({
            "ok": True,
            "attempt_id": attempt.id,
            "upi_intent_url": upi_intent_url,
            "qr_code": qr_code,
            "payment_request_id": str(data.get("payment_request_id") or ""),
            "expires_at": attempt.expires_at.isoformat() if attempt.expires_at else None,
        })


def reconcile_attempt_from_status_api(attempt):
    """Fold Omniware's paymentstatus answer into a still-pending attempt.

    Guide section 6: the server callback can be missed (local backend, a
    network blip), so paymentstatus is the second source of truth. The
    record is re-signed with our salt and run through the exact same
    completion machinery as a real callback. Returns (changed, detail).
    """
    try:
        _sent, response_payload = get_payment_status(attempt.provider_order_id)
    except OmniwareError as exc:
        return False, str(exc)
    data = response_payload.get("data") if isinstance(response_payload, dict) else None
    if isinstance(data, dict):
        records = [data]
    elif isinstance(data, list):
        records = [record for record in data if isinstance(record, dict)]
    else:
        records = []
    record = next(
        (item for item in records
         if str(item.get("order_id") or "").strip() == attempt.provider_order_id),
        records[0] if records else None,
    )
    if record is None:
        return False, "Omniware has no record of this payment yet"
    payload = {
        "order_id": attempt.provider_order_id,
        "transaction_id": str(record.get("transaction_id") or ""),
        "amount": str(record.get("amount") or attempt.order.order_amount),
        "currency": str(record.get("currency") or attempt.order.order_currency or "INR"),
        "response_code": str(record.get("response_code") or ""),
        "response_message": str(record.get("response_message") or ""),
        "status": str(record.get("response_message") or ""),
        "payment_mode": str(record.get("payment_mode") or ""),
        "payment_channel": str(record.get("payment_channel") or ""),
    }
    payload["hash"] = generate_hash(payload, getattr(settings, "OMNIWARE_SALT", ""))
    try:
        updated, _duplicate = process_omniware_callback(payload)
    except (PermissionError, LookupError, ValueError) as exc:
        return False, str(exc)
    return True, updated.status


class CheckoutSessionPaymentStatusView(View):
    def get(self, request, session_id):
        session = CheckoutSession.objects.filter(session_id=session_id).first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        if _is_test_session(session):
            snapshot = session.order_snapshot if isinstance(session.order_snapshot, dict) else {}
            return JsonResponse({
                "ok": True,
                "test_mode": True,
                "status": _test_session_status(session),
                "message": "Simulated test payment result.",
                "order_id": str(snapshot.get("order_id") or ""),
                "transaction_id": str(snapshot.get(TEST_TRANSACTION_KEY) or ""),
                "return_url": session.source_url,
                "updated_at": session.updated_at.isoformat(),
            })
        attempt = session.payment_attempts.first()
        if not attempt:
            return JsonResponse({"ok": True, "status": "NOT_STARTED"})
        reconciled = False
        reconcile_note = ""
        # ?refresh=1 (manual "I've paid" check, plus the page's own
        # reconcile tick): ask Omniware directly so a missed callback cannot
        # stick the page. FAILED is included: a FAILED label may come from a
        # transient read (e.g. 1030 TRANSACTION-INCOMPLETE) while Omniware
        # later settles SUCCESS, and the status API is the source of truth.
        if (request.GET.get("refresh") == "1"
                and attempt.provider in {"omniware", "mock_omniware"}
                and attempt.status in {PaymentAttempt.STATUS_CREATED, PaymentAttempt.STATUS_PENDING, PaymentAttempt.STATUS_FAILED}):
            reconciled, reconcile_note = reconcile_attempt_from_status_api(attempt)
            attempt.refresh_from_db()
        return JsonResponse({
            "ok": True,
            "status": attempt.status,
            "message": attempt.response_message,
            "order_id": attempt.order.merchant_order_id,
            "transaction_id": attempt.provider_transaction_id,
            "amount": str(attempt.order.order_amount),
            "currency": attempt.order.order_currency or "INR",
            "return_url": session.source_url,
            "store_checkout": (session.page_snapshot or {}).get("title") == "shopify",
            "store_return_url": (
                store_products_url(session)
                if attempt.status == PaymentAttempt.STATUS_SUCCESS
                else ""
            ),
            "updated_at": attempt.updated_at.isoformat(),
            "reconciled": reconciled,
            "reconcile_note": reconcile_note,
        })


@method_decorator(csrf_exempt, name="dispatch")
class CheckoutSessionDemoCompleteView(View):
    """Recording-only: mark a checkout session's order paid without Omniware.

    Runs the exact same completion machinery as the real Omniware callback
    (attempt → SUCCESS, order → paid + FUNDS_HELD, settlement + ledger
    rows), driven by a server-generated payload. Only available when the
    local backend runs in mock mode.
    """

    def post(self, request, session_id):
        if not settings.DEBUG or getattr(settings, "PAYMENT_PROVIDER", "") != "mock_omniware":
            return JsonResponse({"ok": False, "error": "demo completion is disabled"}, status=403)
        session = CheckoutSession.objects.select_related("merchant").filter(session_id=session_id).first()
        if not session:
            return JsonResponse({"ok": False, "error": "checkout session not found"}, status=404)
        if _is_test_session(session):
            return JsonResponse({"ok": False, "error": "test sessions use the simulator"}, status=409)
        order = _find_order(session)
        if not order:
            return JsonResponse({"ok": False, "error": "order not found"}, status=404)
        if session.payment_attempts.filter(status=PaymentAttempt.STATUS_SUCCESS).exists():
            return JsonResponse({"ok": True, "status": PaymentAttempt.STATUS_SUCCESS, "order_id": order.merchant_order_id, "reused": True})
        attempt = PaymentAttempt.objects.create(
            order=order,
            checkout_session=session,
            provider="mock_omniware",
            provider_order_id=_provider_order_id(order),
            expires_at=timezone.now() + timezone.timedelta(minutes=10),
            status=PaymentAttempt.STATUS_PENDING,
        )
        payload = {
            "order_id": attempt.provider_order_id,
            "transaction_id": f"DEMO{uuid.uuid4().hex[:18].upper()}",
            "amount": _amount(order.order_amount),
            "currency": order.order_currency or "INR",
            "response_code": "0",
            "response_message": "Payment successful",
            "status": "SUCCESS",
            "payment_mode": "UPI",
            "payment_channel": "Unified Payments Interface QR",
        }
        payload["hash"] = generate_hash(payload, getattr(settings, "OMNIWARE_SALT", ""))
        attempt, _duplicate = process_omniware_callback(payload)
        session.status = CheckoutSession.STATUS_PAYMENT_STARTED
        session.save(update_fields=["status", "updated_at"])
        return JsonResponse({"ok": True, "status": attempt.status, "order_id": order.merchant_order_id})


@method_decorator(csrf_exempt, name="dispatch")
class OmniwarePaymentCallbackView(View):
    def post(self, request):
        payload = {key: request.POST.get(key) for key in request.POST}
        try:
            attempt, duplicate = process_omniware_callback(payload)
        except PermissionError as exc:
            return HttpResponseForbidden(str(exc))
        except LookupError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=404)
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        if request.POST.get("mock_return") == "1" and attempt.checkout_session:
            return redirect(f"{_frontend_return_url(request, attempt.checkout_session)}&status={attempt.status.lower()}")
        return JsonResponse({"ok": True, "duplicate": duplicate, "status": attempt.status})


@method_decorator(csrf_exempt, name="dispatch")
class MockOmniwarePaymentView(View):
    def _attempt(self, provider_uuid):
        if not settings.DEBUG or getattr(settings, "PAYMENT_PROVIDER", "") != "mock_omniware":
            raise Http404
        attempt = PaymentAttempt.objects.select_related("order", "order__merchant", "checkout_session").filter(provider_uuid=provider_uuid).first()
        if not attempt:
            raise Http404
        return attempt

    def get(self, request, provider_uuid):
        return render(request, "payments/mock_omniware_payment.html", {"attempt": self._attempt(provider_uuid)})

    def post(self, request, provider_uuid):
        attempt = self._attempt(provider_uuid)
        outcome = str(request.POST.get("outcome") or "pending")
        codes = {"success": ("0", "Payment successful"), "failed": ("1001", "Payment failed"), "cancelled": ("1043", "Payment cancelled"), "pending": ("1006", "Payment pending")}
        code, message = codes.get(outcome, codes["pending"])
        payload = {
            "order_id": attempt.provider_order_id,
            "transaction_id": f"MOCK{uuid.uuid4().hex[:18].upper()}",
            "amount": _amount(attempt.order.order_amount),
            "currency": attempt.order.order_currency or "INR",
            "response_code": code,
            "response_message": message,
            "status": outcome.upper(),
            "payment_mode": "UPI",
            "payment_channel": "MOCK_OMNIWARE",
            "mock_return": "1",
        }
        payload["hash"] = generate_hash(payload, getattr(settings, "OMNIWARE_SALT", ""))
        attempt, _duplicate = process_omniware_callback(payload)
        return redirect(f"{_frontend_return_url(request, attempt.checkout_session)}&status={attempt.status.lower()}")
