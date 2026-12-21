"""Delete test orders by merchant order id. Dry-run by default.

Lists every related row first; deletes only with --execute, so a typo in
an order id cannot wipe the wrong order. Related payments, ledger entries,
events, notifications, refunds, settlement records, and the exclusive
shipment/snapshot go with the order; PA-control audit rows stay.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from payments.models import OrderInfo


class Command(BaseCommand):
    help = "Delete orders by merchant order id (dry-run unless --execute)."

    def add_arguments(self, parser):
        parser.add_argument("--order", action="append", required=True, help="Merchant order id (repeatable).")
        parser.add_argument("--execute", action="store_true", help="Actually delete. Without it, only lists.")

    def _related(self, order):
        from payments.models import (
            PaymentAttempt,
            PaymentEvent,
            PaymentLedgerEntry,
            PaymentNotification,
            PaymentStateTransition,
        )

        items = {
            "attempts": PaymentAttempt.objects.filter(order=order),
            "events": PaymentEvent.objects.filter(order=order),
            "transitions": PaymentStateTransition.objects.filter(order=order),
            "ledger": PaymentLedgerEntry.objects.filter(order=order),
            "notifications": PaymentNotification.objects.filter(order=order),
        }
        try:
            refund = order.refund_request
        except Exception:
            refund = None
        if refund is not None:
            items["refund_request"] = refund
        try:
            settlement = order.settlement_record
        except Exception:
            settlement = None
        if settlement is not None:
            items["settlement_record"] = settlement
        return items

    def handle(self, *args, **options):
        targets = []
        for merchant_order_id in options["order"]:
            order = OrderInfo.objects.filter(merchant_order_id=merchant_order_id).first()
            if order is None:
                raise CommandError(f"No order found with id {merchant_order_id}")
            targets.append(order)

        for order in targets:
            related = self._related(order)
            counts = {name: (value.count() if hasattr(value, "count") else 1) for name, value in related.items()}
            self.stdout.write(
                f"{order.merchant_order_id}: state={order.payment_state} "
                f"status={order.order_status} amount={order.order_amount} related={counts}"
            )

        if not options["execute"]:
            self.stdout.write(self.style.WARNING("Dry run: nothing deleted. Re-run with --execute."))
            return

        for order in targets:
            merchant_order_id = order.merchant_order_id
            shipment = order.shipment_id
            with transaction.atomic():
                related = self._related(order)
                for value in related.values():
                    value.delete()  # querysets and single rows both support delete()
                order.delete()
                if shipment is not None and not OrderInfo.objects.filter(shipment_id=shipment).exists():
                    try:
                        snapshot = shipment.tracking_snapshot
                    except Exception:
                        snapshot = None
                    if snapshot is not None:
                        snapshot.delete()
                    shipment.delete()
            self.stdout.write(self.style.SUCCESS(f"Deleted {merchant_order_id}"))
