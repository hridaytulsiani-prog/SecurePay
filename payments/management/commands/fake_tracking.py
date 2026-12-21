"""Test helper: attach a fake AWB + courier to any order.

Shows the AWB and courier on the merchant dashboard and creates the
tracking snapshot the TAT clock reads. Delivery itself is NOT marked --
use mark_delivered for that, so the order stays "Waiting delivery".
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from payments.models import OrderInfo
from payments.services.settlement_release import refresh_release_eligibility
from tracking.models import Shipment, TrackingSnapshot


class Command(BaseCommand):
    help = "Attach fake AWB/courier tracking to an order (no delivery yet)."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Merchant order id, e.g. TAT-TEST-1")
        parser.add_argument("--awb", default="", help="AWB to show (auto-made if empty)")
        parser.add_argument("--courier", default="Delhivery", help="Courier name to show")

    def handle(self, *args, **options):
        order = (
            OrderInfo.objects.select_related("shipment_id")
            .filter(Q(merchant_order_id=options["order"]) | Q(pa_order_id=options["order"]))
            .order_by("-order_date")
            .first()
        )
        if order is None:
            raise CommandError(f"No order found with id {options['order']}")

        shipment = order.shipment_id
        if shipment is None:
            shipment = Shipment.objects.create(status="PAID")
            order.shipment_id = shipment
            order.save(update_fields=["shipment_id"])
        if options["awb"]:
            shipment.awb = options["awb"]
        shipment.courier = options["courier"]
        shipment.courier_partner = options["courier"]
        shipment.save(update_fields=["awb", "courier", "courier_partner"])

        snapshot, _ = TrackingSnapshot.objects.get_or_create(
            shipment=shipment,
            defaults={"awb": shipment.awb, "courier": shipment.courier},
        )
        snapshot.awb = shipment.awb
        snapshot.courier = shipment.courier
        snapshot.current_status = "In transit"
        snapshot.normalized_status = "IN_TRANSIT"
        snapshot.last_checked_at = timezone.now()
        snapshot.save()

        refresh_release_eligibility(order)
        self.stdout.write(
            self.style.SUCCESS(
                f"{order.merchant_order_id}: AWB {shipment.awb} via {shipment.courier} "
                f"attached. Still 'Waiting delivery' -- run mark_delivered next."
            )
        )
