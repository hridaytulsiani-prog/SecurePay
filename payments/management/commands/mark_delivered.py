"""Test helper: mark any order as delivered, starting the 12h TAT clock.

Sets the tracking snapshot delivered_at (now, or --hours-ago N to fake
time passing) and recomputes the split-due date immediately, so both
dashboards show it without waiting for the next scanner cycle.

Prefer --force-due for skipping the wait: it keeps the delivery timestamp
(and therefore the displayed split-due date) exactly as-is, arms the order,
and fires the split call right away instead of waiting for the next
scanner cycle.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from payments.models import OrderInfo
from payments.services.settlement_release import (
    process_due_releases,
    refresh_release_eligibility,
    stamp_force_due,
)
from tracking.models import TrackingSnapshot


class Command(BaseCommand):
    help = "Mark an order delivered to start the TAT clock."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Merchant order id, e.g. TAT-TEST-1")
        parser.add_argument(
            "--hours-ago",
            default=0,
            type=float,
            help=(
                "Fake delivery N hours in the past (e.g. 13 to skip the "
                "wait). Unlike a plain re-run, passing this re-anchors the "
                "delivery time, so the split-due date moves and due splits "
                "(simulated for dummy orders) fire immediately."
            ),
        )
        parser.add_argument(
            "--force-due",
            action="store_true",
            help=(
                "Skip the wait without moving any date: anchors delivery at "
                "now (keeps the existing delivery time on re-runs), arms the "
                "order, and fires the split call right away."
            ),
        )

    def handle(self, *args, **options):
        order = (
            OrderInfo.objects.select_related("shipment_id")
            .filter(Q(merchant_order_id=options["order"]) | Q(pa_order_id=options["order"]))
            .order_by("-order_date")
            .first()
        )
        if order is None:
            raise CommandError(f"No order found with id {options['order']}")
        if order.shipment_id is None:
            raise CommandError(
                f"Order {options['order']} has no shipment yet -- run fake_tracking first."
            )

        if options["force_due"]:
            hours_ago = 0.0
        else:
            hours_ago = float(options["hours_ago"] or 0)
        shipment = order.shipment_id
        snapshot, _ = TrackingSnapshot.objects.get_or_create(
            shipment=shipment,
            defaults={"awb": shipment.awb, "courier": shipment.courier or ""},
        )
        if snapshot.delivered_at and not hours_ago:
            # A plain re-run must not move the displayed dates: the first
            # recorded delivery moment wins. But an explicit --hours-ago
            # re-anchors the delivery time, so a backdated run (e.g. 13)
            # makes the order due and fires the split (simulated for dummy
            # orders) right away via process_due_releases below.
            delivered_at = snapshot.delivered_at
        else:
            delivered_at = timezone.now() - timezone.timedelta(hours=hours_ago)
        snapshot.current_status = "Delivered"
        snapshot.normalized_status = "DELIVERED"
        snapshot.delivered_at = delivered_at
        snapshot.last_checked_at = timezone.now()
        snapshot.save()
        if shipment.status != "DELIVERED":
            shipment.status = "DELIVERED"
            shipment.save(update_fields=["status"])
        shipment.add_history("DELIVERED", "Marked delivered by mark_delivered test helper")

        _, _ = refresh_release_eligibility(order)
        if options["force_due"]:
            try:
                stamp_force_due(order, reason="mark_delivered --force-due")
            except ValueError as exc:
                raise CommandError(str(exc))
        # Fire due splits right away instead of waiting for the next scanner
        # cycle (no scanner runs during a recording/test session). Idempotent:
        # already-split orders are skipped, not-yet-due ones simply wait.
        split_note = ""
        fired = process_due_releases(merchant_id=order.merchant_id)
        mine = next(
            (record for record in fired if getattr(record, "order_id", None) == order.id),
            None,
        )
        raw = mine.raw_response if isinstance(getattr(mine, "raw_response", None), dict) else {}
        if mine is not None and raw.get("split_sent"):
            split_note = (
                " Split fired now (simulated)."
                if raw.get("simulated")
                else " Split fired now."
            )
        elif mine is not None and getattr(mine, "error", ""):
            split_note = f" Split not fired: {mine.error}"
        else:
            split_note = " Split not fired (order not due/held)."
        order.refresh_from_db()
        try:
            eligible = order.settlement_record.eligible_at
        except Exception:
            eligible = None
        self.stdout.write(
            self.style.SUCCESS(
                f"{order.merchant_order_id}: delivered at {delivered_at.isoformat()}, "
                f"split due at {eligible.isoformat() if eligible else 'pending refund/state'}.{split_note}"
            )
        )
