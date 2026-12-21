"""Delivery + 12-hour confirmation window before the Omniware split call.

Money rule: the timer never counts from the payment date or the promised
delivery date. It counts from the actual delivery scan:

    eligible_at = actual_delivery_at + SETTLEMENT_CONFIRMATION_HOURS (12)

A split fires only when ``eligible_at`` has passed AND the order is still
``FUNDS_HELD`` with no return/cancel/refund flag. Any return or cancel flag
freezes the order on the refund path instead -- the timer skips it.
"""
import logging
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from payments.adapters.omniware import split_transaction
from payments.models import PaymentAttempt, SettlementRecord
from payments.services.payment_lifecycle import transition_payment_state

logger = logging.getLogger(__name__)


def confirmation_hours():
    try:
        return max(int(getattr(settings, "SETTLEMENT_CONFIRMATION_HOURS", 12)), 0)
    except (TypeError, ValueError):
        return 12


def _parse_ts(value):
    if not value:
        return None
    if hasattr(value, "isoformat"):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip())
        except (TypeError, ValueError):
            return None
    if getattr(settings, "USE_TZ", False) and timezone.is_naive(parsed):
        return timezone.make_aware(parsed)
    return parsed


def actual_delivery_at(order):
    """Return the actual delivery datetime, or None if not delivered yet.

    Truth order: tracking snapshot ``delivered_at`` first, then the
    shipment history's DELIVERED entry, then the shipment status flag.
    The promised delivery date is never used here.
    """
    shipment = getattr(order, "shipment_id", None)
    if shipment is None:
        return None
    snapshot = None
    try:
        # Uses the prefetched cache when the caller prefetched it.
        snapshot = shipment.tracking_snapshot
    except Exception:
        snapshot = None
    if snapshot is None:
        try:
            from tracking.models import TrackingSnapshot

            snapshot = TrackingSnapshot.objects.filter(shipment=shipment).first()
        except Exception:  # tracking tables unavailable -- fall back to shipment
            snapshot = None
    if snapshot is not None and getattr(snapshot, "delivered_at", None):
        return snapshot.delivered_at
    if snapshot is not None and str(getattr(snapshot, "normalized_status", "") or "").upper() == "DELIVERED":
        # Tracking says delivered but carries no timestamp: fall back to
        # when the courier last confirmed it, so the clock still starts.
        fallback = getattr(snapshot, "last_checked_at", None) or getattr(snapshot, "updated_at", None)
        if fallback is not None:
            logger.warning(
                "Snapshot for shipment %s is DELIVERED without delivered_at; "
                "using %s as the delivery time.",
                getattr(shipment, "awb", "?"),
                fallback,
            )
            return fallback
    for entry in reversed(getattr(shipment, "history", None) or []):
        if str((entry or {}).get("status") or "").upper() == "DELIVERED":
            parsed = _parse_ts((entry or {}).get("ts"))
            if parsed is not None:
                return parsed
    if str(getattr(shipment, "status", "") or "").upper() == "DELIVERED":
        return getattr(shipment, "created_at", None)
    return None


def refresh_release_eligibility(order):
    """Recompute ``eligible_at`` from the latest delivery scan.

    Called on every timer run, so a delivery that moves (10th -> 15th)
    automatically pushes the split date. Returns ``(record, delivered_at)``.
    Orders that are not ``FUNDS_HELD`` keep whatever they have.
    """
    try:
        record = order.settlement_record
    except Exception:
        record = None
    if record is None:
        record = SettlementRecord.objects.create(
            order=order,
            provider=order.payment_provider or "omniware",
            gross_amount=order.order_amount,
        )
    if order.payment_state != "FUNDS_HELD":
        return record, actual_delivery_at(order)
    delivered_at = actual_delivery_at(order)
    if delivered_at is None:
        if record.eligible_at is not None:
            record.eligible_at = None
            record.save(update_fields=["eligible_at", "updated_at"])
        return record, None
    eligible_at = delivered_at + timezone.timedelta(hours=confirmation_hours())
    if record.eligible_at != eligible_at:
        record.eligible_at = eligible_at
        record.save(update_fields=["eligible_at", "updated_at"])
    return record, delivered_at


def _split_payload(order, record):
    """Build the spec-shaped split payload.

    {"order_id": <provider order id>,
     "split_info": {"vendors": [{"vendor_code", "split_amount_percentage"}]}}
    Single-vendor case (one Ecom store = one vendor): the whole amount goes
    to the merchant's KYC-approved vendor_code as 100%. Raises a plain error
    when no approved vendor is mapped, so the record shows WHY instead of a
    provider "Split Info field is required".
    """
    import json

    from payments.models import MerchantProviderProfile

    attempt = (
        order.payment_attempts.filter(provider="omniware", status=PaymentAttempt.STATUS_SUCCESS)
        .order_by("-id")
        .first()
    )
    # You hand us YOUR id (ES-26337-...); the gateway only knows the provider
    # id (ESP...) sent at payment time -- the translation above is intended.
    # Split only exists for money Omniware actually received: mock/demo/test
    # payments (txn like DEMO...) never reached the gateway, so Omniware will
    # always answer "Order Id invalid" for them -- fail here with the reason.
    # A real Omniware payment always leaves a successful omniware attempt, so
    # its absence (even when the provider flag says omniware, which the mock
    # callback also sets) means "not a gateway transaction".
    provider_order_id = (attempt.provider_order_id if attempt else "") or order.pa_order_id or ""
    if not provider_order_id:
        raise ValueError("Provider order id is required for split")
    profile = MerchantProviderProfile.objects.filter(
        merchant=order.merchant,
        provider="omniware",
        vendor_status=MerchantProviderProfile.STATUS_APPROVED,
    ).first()
    if profile is None or not profile.vendor_code:
        raise ValueError(
            f"No approved Omniware vendor mapped for merchant {order.merchant_id}: "
            "submit KYC / addvendor and wait for approval first."
        )
    # Single vendor takes 100%: the gateway demands a "split amount
    # percentage" field whenever no fixed-amount field is present, so a lone
    # vendor is expressed as a full 100% split (override the percent only if
    # multi-vendor shares ever apply).
    percent = str(getattr(settings, "OMNIWARE_SPLIT_PERCENT", "100") or "100")
    info_field = getattr(settings, "OMNIWARE_SPLIT_INFO_FIELD", "split_info")
    return {
        "order_id": provider_order_id,
        info_field: json.dumps(
            {"vendors": [{"vendor_code": profile.vendor_code, "split_amount_percentage": percent}]},
            separators=(",", ":"),
        ),
    }


def resolve_split_route(order):
    """Decide how an order's split must run: gateway, dummy, or unknown.

    gateway: a successful Omniware attempt exists, or (legacy records) the
        provider flag is omniware with a provider order id and no
        non-Omniware success exists. Only these touch the real API.
    dummy: paid successfully but NOT via Omniware (mock/demo/test). These
        never touch the gateway; the timer records a clearly-marked
        simulated split instead so testing still shows the message.
    unknown: no successful payment at all -- nothing to split.
    """
    gw_attempt = (
        order.payment_attempts.filter(provider="omniware", status=PaymentAttempt.STATUS_SUCCESS)
        .order_by("-id")
        .first()
    )
    if gw_attempt is not None:
        return ("gateway", gw_attempt)
    other_success = (
        order.payment_attempts.filter(status=PaymentAttempt.STATUS_SUCCESS)
        .order_by("-id")
        .first()
    )
    if other_success is not None:
        return ("dummy", other_success)
    if (order.payment_provider or "") == "omniware" and order.pa_order_id:
        return ("gateway", None)
    return ("unknown", None)


def _force_due(record):
    """True when a test skip armed this record to fire on the next cycle.

    The marker lives in raw_response["tat"] so the displayed deadline
    (eligible_at) never moves: firing reads the marker, display reads the
    date. Consumed automatically when the split result is recorded.
    """
    raw = record.raw_response if isinstance(record.raw_response, dict) else {}
    tat = raw.get("tat")
    return bool(isinstance(tat, dict) and tat.get("force_due"))


def stamp_force_due(order, reason="test skip"):
    """Arm a delivered order to split on the next cycle without moving dates.

    Keeps actual_delivery_at and eligible_at exactly as they are (so both
    UIs keep showing the same stable deadline) and only adds the firing
    marker. Raises when nothing is delivered yet.
    """
    from django.utils import timezone as tz

    if actual_delivery_at(order) is None:
        raise ValueError("No delivery recorded yet: mark the order delivered first.")
    record, _ = refresh_release_eligibility(order)
    raw = record.raw_response if isinstance(record.raw_response, dict) else {}
    tat = dict(raw.get("tat") or {})
    tat.update({"force_due": True, "at": tz.now().isoformat(), "reason": reason})
    raw["tat"] = tat
    record.raw_response = raw
    record.save(update_fields=["raw_response", "updated_at"])
    return record


def _split_already_sent(record):
    raw = record.raw_response if isinstance(record.raw_response, dict) else {}
    return bool(raw.get("split_sent"))


def process_due_releases(provider=None, merchant_id=None):
    """Fire the split call for every due, still-held order. Idempotent.

    Due means ``eligible_at <= now`` (delivery + 12h passed). Each order is
    split at most once: records already marked with a sent split are skipped,
    and a second run over the same order is a no-op. Gateway orders call the
    real API; dummy (mock/demo/test) payments get a clearly-marked simulated
    split and never touch the gateway.
    """
    now = timezone.now()
    records = SettlementRecord.objects.select_related(
        "order", "order__merchant", "order__shipment_id"
    ).filter(
        status__in=[
            SettlementRecord.STATUS_PENDING,
            SettlementRecord.STATUS_PROCESSING,
            # A failed split never reached Omniware with a stored proof, so it
            # is safe to retry: the payload is identical every time, keyed by
            # the provider transaction id.
            SettlementRecord.STATUS_FAILED,
        ],
        eligible_at__lte=now,
    )
    if provider:
        records = records.filter(provider=provider)
    if merchant_id is not None:
        records = records.filter(order__merchant_id=merchant_id)
    results = []
    for record in records:
        order = record.order
        # Money guard: only still-held money with no refund activity moves.
        if order.payment_state != "FUNDS_HELD":
            continue
        # Re-read delivery first: a date that moved (10th -> 15th) must push
        # the split even when this service is called without the command.
        # One bad order must never kill the whole cycle.
        try:
            record, _ = refresh_release_eligibility(order)
        except Exception:
            logger.exception("Skipping order %s: eligibility refresh failed", order.merchant_order_id)
            continue
        if record.eligible_at is None or record.eligible_at > timezone.now():
            if not _force_due(record):
                continue
        if _split_already_sent(record):
            continue
        route, route_attempt = resolve_split_route(order)
        if route == "unknown":
            record.error = "No successful payment found for split"
            record.last_checked_at = timezone.now()
            record.save(update_fields=["error", "last_checked_at", "updated_at"])
            results.append(record)
            continue
        if route == "dummy":
            # Test payment (mock/demo): never call the gateway. Record a
            # clearly-marked simulated split so the UI shows the message.
            with transaction.atomic():
                transition_payment_state(
                    order,
                    "SETTLEMENT_ELIGIBLE",
                    "tat_timer",
                    {
                        "simulated": True,
                        "provider": route_attempt.provider,
                        "provider_transaction_id": route_attempt.provider_transaction_id,
                        "eligible_at": record.eligible_at.isoformat() if record.eligible_at else None,
                    },
                )
                record.status = SettlementRecord.STATUS_PROCESSING
                record.raw_response = {
                    "split_sent": True,
                    "simulated": True,
                    "split_payload": {
                        "order_id": route_attempt.provider_order_id or order.pa_order_id,
                        "merchant_order_id": order.merchant_order_id,
                        "provider": route_attempt.provider,
                        "transaction_id": route_attempt.provider_transaction_id,
                    },
                    "split_response": {
                        "status": "accepted",
                        "mock": True,
                        "message": (
                            f"Simulated split for test payment via {route_attempt.provider}; "
                            "the gateway was not called."
                        ),
                    },
                }
                record.last_checked_at = timezone.now()
                record.error = ""
                record.save()
            results.append(record)
            continue
        try:
            payload = _split_payload(order, record)
        except ValueError as exc:
            # e.g. no approved vendor mapped yet: park it as FAILED with the
            # reason visible, retry automatically once the vendor is approved.
            record.status = SettlementRecord.STATUS_FAILED
            record.error = str(exc)
            record.last_checked_at = timezone.now()
            record.save(update_fields=["status", "error", "last_checked_at", "updated_at"])
            results.append(record)
            continue
        if not payload.get("order_id"):
            record.error = "Provider order id is required for split"
            record.last_checked_at = now
            record.save(update_fields=["error", "last_checked_at", "updated_at"])
            results.append(record)
            continue
        try:
            with transaction.atomic():
                transition_payment_state(
                    order,
                    "SETTLEMENT_ELIGIBLE",
                    "tat_timer",
                    {"eligible_at": record.eligible_at.isoformat() if record.eligible_at else None},
                )
                _sent, response = split_transaction(payload)
                record.status = SettlementRecord.STATUS_PROCESSING
                record.raw_response = {
                    "split_sent": True,
                    "split_payload": payload,
                    "split_response": response if isinstance(response, dict) else {"raw": str(response)[:500]},
                }
                record.last_checked_at = timezone.now()
                record.error = ""
                record.save()
        except Exception as exc:
            logger.exception("Split call failed for order %s", order.merchant_order_id)
            record.status = SettlementRecord.STATUS_FAILED
            record.error = str(exc)
            record.last_checked_at = timezone.now()
            try:
                record.save(update_fields=["status", "error", "last_checked_at", "updated_at"])
            except Exception:
                logger.exception("Could not persist split failure for order %s", order.id)
        results.append(record)
    return results
