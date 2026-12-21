"""Recording helper: arrange a return pickup and email the customer.

Run after the merchant accepts a wrong-item return request. Creates (or
reuses) the order's ReturnShipment, stamps the pickup date + courier + a
return AWB (auto-generated dummy DUMMYRETxxxxxx unless --awb is given),
and emails the customer when and how the return will be picked up.
No label PDF upload is needed after this: the dummy AWB covers test orders.
"""
import argparse
import random
import string
from datetime import datetime, time, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

from adminpanel.models import CustomerIssue
from payments.models.orderinfo import OrderInfo
from tracking.models.return_shipment import ReturnShipment


def _find_order(merchant_order_id):
    return (
        OrderInfo.objects.select_related("merchant", "customer_info", "shipment_id")
        .filter(
            Q(merchant_order_id=merchant_order_id)
            | Q(pa_order_id=merchant_order_id)
        )
        .order_by("-order_date")
        .first()
    )


def _parse_pickup(value):
    if not value:
        return timezone.now() + timezone.timedelta(days=1)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise CommandError("Pick up date must look like 2026-12-20 or 2026-12-20T10:00.")
    if parsed.hour == 0 and parsed.minute == 0 and len(value.strip()) == 10:
        parsed = parsed.replace(hour=10)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def _make_dummy_awb():
    suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    return f"DUMMYRET{suffix}"


def _find_return_issue(order):
    refs = [
        order.merchant_order_id,
        order.pa_order_id,
        getattr(order.shipment_id, "awb", "") or "",
    ]
    return (
        CustomerIssue.objects.filter(
            order_ref__in=[ref for ref in refs if ref],
            issue_type__in=["wrong_item", "damaged"],
        )
        .order_by("-created_at")
        .first()
    )


class Command(BaseCommand):
    help = "Arrange a return pickup for an order and email the pickup details to the customer."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Merchant order id (e.g. ES-26337-RE4Y).")
        parser.add_argument(
            "--pickup-date",
            default="",
            help="Pickup date as YYYY-MM-DD or full ISO datetime. Defaults to tomorrow 10:00.",
        )
        parser.add_argument("--courier", default="", help="Courier for the return pickup (defaults to the forward courier).")
        parser.add_argument(
            "--awb",
            default="",
            help="Return AWB. Defaults to an auto-generated dummy AWB (DUMMYRETxxxxxx), so no label upload is needed for test orders.",
        )

    def handle(self, *args, **options):
        order = _find_order(options["order"])
        if order is None:
            raise CommandError(f"No order found with id {options['order']}")
        if order.payment_state not in ("FUNDS_HELD", "SETTLEMENT_ELIGIBLE", "SETTLEMENT_PROCESSING", "SETTLED"):
            raise CommandError(
                f"Order {order.merchant_order_id} is not paid (state={order.payment_state or 'CREATED'}); record the payment first."
            )

        pickup_date = _parse_pickup(str(options.get("pickup_date") or "").strip())
        courier = (options.get("courier") or "").strip() or getattr(order.shipment_id, "courier", "") or ""

        shipment = (
            order.return_shipments.exclude(status=ReturnShipment.STATUS_CANCELLED).order_by("-created_at").first()
        )
        if shipment is not None and shipment.status == ReturnShipment.STATUS_DELIVERED:
            raise CommandError(f"Return for order {order.merchant_order_id} is already delivered; nothing to arrange.")
        if shipment is None:
            shipment = ReturnShipment(order=order)
        awb = (options.get("awb") or "").strip() or shipment.awb or _make_dummy_awb()
        shipment.awb = awb
        shipment.courier = courier
        shipment.pickup_date = pickup_date
        if shipment.status == ReturnShipment.STATUS_CREATED:
            shipment.status = ReturnShipment.STATUS_PICKUP_SCHEDULED
        shipment.save()
        shipment.add_history("PICKUP_SCHEDULED", f"Pickup arranged for {pickup_date.isoformat()} via {courier or 'courier'} (return AWB: {awb})")

        issue = _find_return_issue(order)
        customer = order.customer_info
        customer_email = (getattr(customer, "customer_email", "") or "").strip()
        customer_name = (getattr(customer, "customer_name", "") or "").strip() or "Customer"
        emailed = False
        if customer_email:
            subject = f"Return pickup arranged for your order {order.merchant_order_id}"
            lines = [
                f"Hi {customer_name},",
                "",
                f"The merchant has accepted your return request for order {order.merchant_order_id}.",
            ]
            if issue is not None:
                lines.append(f"Your issue reference is {issue.reference}.")
            lines.extend(
                [
                    "",
                    f"Our courier partner ({courier or 'the assigned courier'}) will pick up the item on "
                    f"{pickup_date.strftime('%d %b %Y, %I:%M %p')}.",
                    "Please keep the item packed and ready, and share the pickup OTP if the courier asks for one.",
                    "",
                    "EscroSafe Support",
                ]
            )
            send_mail(
                subject,
                "\n".join(lines),
                getattr(settings, "DEFAULT_FROM_EMAIL", None),
                [customer_email],
                fail_silently=False,
            )
            emailed = True

        self.stdout.write(
            self.style.SUCCESS(
                f"Return pickup arranged for {order.merchant_order_id}: "
                f"{pickup_date.isoformat()} via {courier or 'courier'} "
                f"(return AWB: {awb}). No label upload needed."
                + (" Customer emailed at " + customer_email + "." if emailed else " No customer email on file; nothing sent.")
                + (f" Linked issue: {issue.reference}." if issue is not None else "")
            )
        )
