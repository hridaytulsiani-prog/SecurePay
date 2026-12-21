"""Recording helper: mark a return shipment delivered and nudge the merchant.

Sets the return leg to DELIVERED (optionally backdated with --hours-ago so
any wait can be skipped in recordings) and creates the merchant
notification asking them to open the issue and verify the goods.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

from payments.models.orderinfo import OrderInfo
from payments.models.payment_lifecycle import PaymentNotification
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


class Command(BaseCommand):
    help = "Mark a return shipment delivered and notify the merchant to verify it."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Merchant order id (e.g. ES-26337-RE4Y).")
        parser.add_argument(
            "--hours-ago",
            default=0,
            type=float,
            help="Backdate the delivery N hours (e.g. 13 to skip any wait).",
        )

    def handle(self, *args, **options):
        order = _find_order(options["order"])
        if order is None:
            raise CommandError(f"No order found with id {options['order']}")
        shipment = (
            order.return_shipments.exclude(status=ReturnShipment.STATUS_CANCELLED).order_by("-created_at").first()
        )
        if shipment is None:
            raise CommandError(
                f"No return shipment for order {order.merchant_order_id}; run arrange_return_pickup first."
            )
        if shipment.status == ReturnShipment.STATUS_DELIVERED:
            delivered_at = shipment.delivered_at or timezone.now()
        else:
            delivered_at = timezone.now() - timezone.timedelta(hours=float(options.get("hours_ago") or 0))
            shipment.delivered_at = delivered_at
            shipment.status = ReturnShipment.STATUS_DELIVERED
            shipment.save(update_fields=["delivered_at", "status", "updated_at"])
        shipment.add_history("DELIVERED", "Return delivered back (marked by mark_return_delivered)")
        order.refresh_from_db()

        merchant = order.merchant
        merchant_name = merchant.merchant_name if merchant else "Merchant"
        merchant_email = (merchant.merchant_email if merchant else "") or ""
        subject = f"Return received for order {order.merchant_order_id} - please verify"
        body_lines = [
            f"Hi {merchant_name},",
            "",
            f"The return shipment for order {order.merchant_order_id} was delivered back",
            f"at {delivered_at.strftime('%d %b %Y, %I:%M %p')}",
            f"(return AWB: {shipment.awb or 'n/a'}, courier: {shipment.courier or 'n/a'}).",
            "",
            "Please open the customer issue and verify the returned goods",
            "(correct item vs incorrect item) so EscroSafe can release or hold the refund.",
            "",
            "EscroSafe Support",
        ]
        body = "\n".join(body_lines)
        notification, portal_created = PaymentNotification.objects.get_or_create(
            dedupe_key=f"DASHBOARD:return_verify:{order.merchant_order_id}",
            defaults={
                "merchant": merchant,
                "order": order,
                "event_type": "return_verify_requested",
                "channel": PaymentNotification.CHANNEL_DASHBOARD,
                "title": subject,
                "message": body,
                "status": PaymentNotification.STATUS_SENT,
                "metadata": {
                    "order_id": order.merchant_order_id,
                    "return_shipment_id": shipment.id,
                    "return_awb": shipment.awb,
                },
                "sent_at": timezone.now(),
            },
        )
        emailed = False
        if portal_created and merchant_email:
            try:
                send_mail(
                    subject,
                    body,
                    getattr(settings, "DEFAULT_FROM_EMAIL", None),
                    [merchant_email],
                    fail_silently=False,
                )
                emailed = True
            except Exception as exc:
                raise CommandError(f"Delivered, but the merchant email failed: {exc}")

        self.stdout.write(
            self.style.SUCCESS(
                f"Return for {order.merchant_order_id} marked delivered at {delivered_at.isoformat()}."
                + (" Merchant notified (dashboard + email). Verify it in Customer Issues." if emailed or portal_created else " Dashboard notification already existed.")
            )
        )
