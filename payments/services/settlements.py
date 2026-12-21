import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from payments.adapters.omniware import OmniwareError, get_settlement_details
from payments.models import PaymentAttempt, PaymentLedgerEntry, PaymentNotification, SettlementRecord
from .payment_lifecycle import transition_payment_state

logger = logging.getLogger(__name__)


def _settlement_url(provider, settlement):
    templates = getattr(settings, "PAYMENT_SETTLEMENT_URLS", {}) or {}
    template = templates.get(provider, "")
    if not template:
        return ""
    return template.format(order_id=settlement.order.merchant_order_id, payment_id=settlement.order.pa_payment_id or "")


def fetch_settlement_status(settlement):
    url = _settlement_url(settlement.provider, settlement)
    if not url:
        return {"status": "PENDING", "configured": False}
    headers = getattr(settings, "PAYMENT_SETTLEMENT_HEADERS", {}) or {}
    response = requests.get(url, headers=headers, timeout=20)
    response.raise_for_status()
    return response.json()


@transaction.atomic
def apply_settlement_status(settlement, payload, source="settlement_poll"):
    status_text = str(payload.get("status") or payload.get("state") or "PENDING").upper()
    settlement.last_checked_at = timezone.now()
    tat_marker = None
    if isinstance(settlement.raw_response, dict):
        tat_marker = settlement.raw_response.get("tat")
    settlement.raw_response = payload
    if isinstance(tat_marker, dict) and isinstance(settlement.raw_response, dict):
        # A test force-due marker is firing state, not gateway data: the sync
        # poll must not wipe it.
        settlement.raw_response["tat"] = tat_marker
    if status_text in {"SETTLED", "SUCCESS", "COMPLETED", "PAID"}:
        order = settlement.order
        gross_amount = Decimal(str(payload.get("grossAmount") or order.order_amount))
        if gross_amount != order.order_amount:
            settlement.status = SettlementRecord.STATUS_MISMATCH
            settlement.gross_amount = gross_amount
            settlement.error = f"Gross settlement amount {gross_amount} does not match order amount {order.order_amount}"
            settlement.save()
            return settlement
        if order.payment_state == "FUNDS_HELD":
            transition_payment_state(order, "SETTLEMENT_ELIGIBLE", source, {"settlement": payload})
        if order.payment_state == "SETTLEMENT_ELIGIBLE":
            transition_payment_state(order, "SETTLEMENT_PROCESSING", source, {"settlement": payload})
        if order.payment_state == "SETTLEMENT_PROCESSING":
            transition_payment_state(order, "SETTLED", source, {"settlement": payload})
        settlement.status = SettlementRecord.STATUS_SETTLED
        settlement.settlement_id = str(payload.get("settlementId") or payload.get("id") or settlement.settlement_id)
        settlement.gross_amount = gross_amount
        settlement.fee_amount = Decimal(str(payload.get("feeAmount") or "0"))
        settlement.net_amount = Decimal(str(payload.get("netAmount") or settlement.gross_amount - settlement.fee_amount))
        settlement.settled_at = timezone.now()
        if not PaymentLedgerEntry.objects.filter(order=order, entry_type=PaymentLedgerEntry.ENTRY_SETTLEMENT, reference=settlement.settlement_id).exists():
            PaymentLedgerEntry.objects.create(order=order, entry_type=PaymentLedgerEntry.ENTRY_SETTLEMENT, amount=settlement.net_amount, currency=order.order_currency, reference=settlement.settlement_id, metadata=payload)
        PaymentNotification.objects.get_or_create(
            dedupe_key=f"DASHBOARD:settled:{order.id}:{settlement.settlement_id}",
            defaults={"merchant": order.merchant, "order": order, "event_type": "settled", "channel": PaymentNotification.CHANNEL_DASHBOARD, "title": "Payment settled", "message": f"Payment for order {order.merchant_order_id} has settled.", "status": PaymentNotification.STATUS_SENT, "sent_at": timezone.now(), "metadata": payload},
        )
        email_notification, created = PaymentNotification.objects.get_or_create(
            dedupe_key=f"EMAIL:settled:{order.id}:{settlement.settlement_id}",
            defaults={"merchant": order.merchant, "order": order, "event_type": "settled", "channel": PaymentNotification.CHANNEL_EMAIL, "title": "Payment settled", "message": f"Payment for order {order.merchant_order_id} has settled.", "status": PaymentNotification.STATUS_PENDING, "metadata": payload},
        )
        if created:
            try:
                send_mail(email_notification.title, email_notification.message, settings.DEFAULT_FROM_EMAIL, [order.merchant.merchant_email])
                email_notification.status = PaymentNotification.STATUS_SENT
                email_notification.sent_at = timezone.now()
                email_notification.save(update_fields=["status", "sent_at"])
            except Exception as exc:
                logger.exception("Settlement notification email failed")
                email_notification.status = PaymentNotification.STATUS_FAILED
                email_notification.metadata = {**(email_notification.metadata or {}), "error": str(exc)}
                email_notification.save(update_fields=["status", "metadata"])
    elif status_text in {"FAILED", "ERROR", "MISMATCH"}:
        settlement.status = SettlementRecord.STATUS_MISMATCH if status_text == "MISMATCH" else SettlementRecord.STATUS_FAILED
        settlement.error = str(payload.get("message") or payload.get("error") or "Settlement failed")
    else:
        settlement.status = SettlementRecord.STATUS_PENDING
    settlement.save()
    return settlement


def _is_no_record_error(exc):
    """Guide 10.x answers 404 "No record found" when nothing settled yet."""
    return "no record found" in str(exc).lower()


def _parse_omniware_datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.strptime(str(value).strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    if getattr(settings, "USE_TZ", False) and timezone.is_naive(parsed):
        return timezone.make_aware(parsed)
    return parsed


def _decimal_or_none(value):
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _mark_checked(record):
    record.last_checked_at = timezone.now()
    record.save(update_fields=["last_checked_at", "updated_at"])
    return record


def sync_omniware_settlement_record(record):
    """Refresh one Omniware SettlementRecord from getsettlementdetails.

    Row semantics come straight from the integration guide: a blank
    ``bank_reference`` means the amount is not settled yet, and a 404 "No
    record found" means settlements have not been calculated yet -- both keep
    the record pending instead of failing it.
    """
    order = record.order
    attempt = (
        order.payment_attempts.filter(provider="omniware", status=PaymentAttempt.STATUS_SUCCESS)
        .order_by("-id")
        .first()
    )
    provider_order_id = (attempt.provider_order_id if attempt else "") or order.pa_order_id or ""
    provider_payment_id = (attempt.provider_transaction_id if attempt else "") or order.pa_payment_id or ""
    payload = {}
    if provider_order_id:
        payload["order_id"] = provider_order_id
    if provider_payment_id:
        payload["transaction_id"] = provider_payment_id
    if not payload:
        return _mark_checked(record)

    try:
        _sent, response = get_settlement_details(payload)
    except OmniwareError as exc:
        if _is_no_record_error(exc):
            return _mark_checked(record)
        raise
    rows = response.get("data") if isinstance(response, dict) else None
    rows = rows if isinstance(rows, list) else []
    row = None
    for candidate in rows:
        if isinstance(candidate, dict) and provider_payment_id and str(candidate.get("transaction_id") or "") == provider_payment_id:
            row = candidate
            break
    if row is None:
        row = next((candidate for candidate in rows if isinstance(candidate, dict)), None)
    if row is None:
        return _mark_checked(record)

    completed = str(row.get("completed") or "").strip().lower() == "y"
    bank_reference = str(row.get("bank_reference") or "").strip()
    if completed and bank_reference:
        status_text = "SETTLED"
    elif completed:
        status_text = "PROCESSING"
    else:
        status_text = "PENDING"

    gross = _decimal_or_none(row.get("gross_transaction_amount"))
    fee = (_decimal_or_none(row.get("tdr_amount")) or Decimal("0")) + (_decimal_or_none(row.get("tax_on_tdr_amount")) or Decimal("0"))
    net = _decimal_or_none(row.get("amount_reimbursed"))

    record.settlement_id = str(row.get("settlement_id") or record.settlement_id)
    record.bank_reference = bank_reference
    if gross is not None:
        record.gross_amount = gross
    record.fee_amount = fee
    if net is not None:
        record.net_amount = net
    settled_at = _parse_omniware_datetime(row.get("settlement_datetime"))
    if settled_at is not None:
        record.settled_at = settled_at

    normalized = {
        "status": status_text,
        "grossAmount": str(record.gross_amount) if record.gross_amount is not None else "",
        "feeAmount": str(fee),
        "netAmount": str(record.net_amount) if record.net_amount is not None else "",
        "settlementId": record.settlement_id,
        "bankReference": bank_reference,
        "settledAt": str(row.get("settlement_datetime") or ""),
        "omniware": row,
    }
    return apply_settlement_status(record, normalized, source="omniware_settlement_details")


def process_due_settlements(provider=None, merchant_id=None):
    records = SettlementRecord.objects.select_related("order", "order__merchant").filter(status__in=[SettlementRecord.STATUS_PENDING, SettlementRecord.STATUS_PROCESSING])
    if provider:
        records = records.filter(provider=provider)
    if merchant_id is not None:
        records = records.filter(order__merchant_id=merchant_id)
    results = []
    for settlement in records:
        try:
            settlement.status = SettlementRecord.STATUS_PROCESSING
            settlement.save(update_fields=["status", "updated_at"])
            if settlement.provider == "omniware":
                results.append(sync_omniware_settlement_record(settlement))
            else:
                results.append(apply_settlement_status(settlement, fetch_settlement_status(settlement)))
        except Exception as exc:
            logger.exception("Settlement check failed for order %s", settlement.order_id)
            settlement.status = SettlementRecord.STATUS_FAILED
            settlement.error = str(exc)
            settlement.last_checked_at = timezone.now()
            settlement.save(update_fields=["status", "error", "last_checked_at", "updated_at"])
    return results
