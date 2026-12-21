"""Seed one realistic demo order that has BOTH a forward shipment and a return shipment.

Creates (idempotent — re-running only fills in what is still missing) a
paid order with a delivered Delhivery forward leg plus a live Shiprocket
return leg, together with a wrong-item customer ticket and the merchant's
return-accepted resolution thread, so the admin order report
(/dashboard/order-check) shows how two AWBs plus both ticket columns
render for the same order id:

    python manage.py seed_demo_return_order

Then open /dashboard/order-check?order=ES-90117-DM01 in the admin panel.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from adminpanel.models import (
    CustomerIssue,
    CustomerIssueMessage,
    CustomerIssueNote,
    MerchantIssue,
    MerchantIssueMessage,
    MerchantIssueNote,
)
from payments.models.customerinfo import CustomerInfo
from payments.models.merchantinfo import MerchantInfo
from payments.models.orderinfo import OrderInfo
from tracking.models.return_shipment import ReturnShipment
from tracking.models.trackinginfo import Shipment

DEMO_ORDER_ID = "ES-90117-DM01"
DEMO_PA_ORDER_ID = "90765123"
DEMO_FORWARD_AWB = "482917465230"
DEMO_RETURN_AWB = "SR0004417208"
DEMO_MERCHANT_KEY = "JFWHUBDEMO01"
DEMO_CUSTOMER_PHONE = "9876543210"


class Command(BaseCommand):
    help = "Seed a demo order with forward + return AWBs plus wrong-item tickets for the order report page."

    def handle(self, *args, **options):
        now = timezone.now()
        order = (
            OrderInfo.objects.select_related("merchant", "customer_info", "shipment_id")
            .filter(merchant_order_id=DEMO_ORDER_ID)
            .first()
        )
        if order is not None:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Demo order {DEMO_ORDER_ID} already exists. "
                    f"Open /dashboard/order-check?order={DEMO_ORDER_ID} to see both AWBs."
                )
            )
        else:
            order = self._seed_order(now)
            self.stdout.write(
                self.style.SUCCESS(
                    f"Seeded demo order {DEMO_ORDER_ID}: forward AWB {DEMO_FORWARD_AWB} (Delhivery, delivered) "
                    f"+ return AWB {DEMO_RETURN_AWB} (Shiprocket, in transit). "
                    f"Open /dashboard/order-check?order={DEMO_ORDER_ID} to see both legs."
                )
            )

        self._seed_issues(order, now)
        self.stdout.write(
            self.style.SUCCESS(
                f"Demo tickets ready for {DEMO_ORDER_ID}: wrong-item customer issue plus "
                f"the merchant's return-accepted resolution thread."
            )
        )
        self._verify_demo_presence(order)

    def _seed_order(self, now):
        merchant, _ = MerchantInfo.objects.get_or_create(
            merchant_key=DEMO_MERCHANT_KEY,
            defaults={
                "merchant_salt": "DEMOFOOTWEARSALT01",
                "merchant_name": "Jaipur Footwear Hub",
                "merchant_email": "care@jaipurfootwear.in",
                "merchant_phone": "9829012345",
                "merchant_address": "14 MI Road, Jaipur, Rajasthan 302001",
                "password": "demo-password-placeholder",
            },
        )
        customer, _ = CustomerInfo.objects.get_or_create(
            customer_phone=DEMO_CUSTOMER_PHONE,
            defaults={
                "customer_name": "Aarav Sharma",
                "customer_email": "aarav.sharma@example.com",
                "customer_address": "B-402, Lotus Residency, Andheri West, Mumbai 400053",
            },
        )

        forward = Shipment.objects.create(
            awb=DEMO_FORWARD_AWB,
            courier="Delhivery",
            courier_partner="Delhivery",
            pa_order_id=DEMO_PA_ORDER_ID,
            status="DELIVERED",
            ship_to_address=customer.customer_address,
            ship_to_pincode="400053",
            history=[
                {"ts": (now - timedelta(days=12)).isoformat(), "status": "CREATED", "note": "Label uploaded by merchant"},
                {"ts": (now - timedelta(days=11)).isoformat(), "status": "IN_TRANSIT", "note": "Picked up from Jaipur hub"},
                {"ts": (now - timedelta(days=10)).isoformat(), "status": "OUT_FOR_DELIVERY", "note": "Out for delivery in Mumbai"},
                {"ts": (now - timedelta(days=9)).isoformat(), "status": "DELIVERED", "note": "Delivered to customer"},
            ],
        )

        order = OrderInfo.objects.create(
            merchant=merchant,
            customer_info=customer,
            merchant_order_id=DEMO_ORDER_ID,
            pa_order_id=DEMO_PA_ORDER_ID,
            pa_payment_id="pay_90765123ABCD",
            order_amount="1499.00",
            order_currency="INR",
            order_status="PAID",
            payment_state="FUNDS_HELD",
            payment_provider="Razorpay",
            shipment_id=forward,
        )
        OrderInfo.objects.filter(pk=order.pk).update(order_date=now - timedelta(days=12))

        ReturnShipment.objects.create(
            order=order,
            awb=DEMO_RETURN_AWB,
            courier="Shiprocket",
            status=ReturnShipment.STATUS_IN_TRANSIT,
            pickup_date=now - timedelta(days=1),
            history=[
                {"ts": (now - timedelta(days=2)).isoformat(), "status": "CREATED", "note": "Return requested: wrong item delivered"},
                {"ts": (now - timedelta(days=1)).isoformat(), "status": "PICKUP_SCHEDULED", "note": "Pickup arranged with Shiprocket"},
                {"ts": now.isoformat(), "status": "IN_TRANSIT", "note": "Return parcel moving to Jaipur hub"},
            ],
        )
        return order

    def _seed_issues(self, order, now):
        merchant = order.merchant
        customer = order.customer_info
        shipment = order.shipment_id

        if not CustomerIssue.objects.filter(order_ref=DEMO_ORDER_ID).exists():
            ticket = CustomerIssue.objects.create(
                customer_name=customer.customer_name,
                customer_phone=customer.customer_phone,
                customer_email=customer.customer_email,
                order_ref=DEMO_ORDER_ID,
                order={
                    "merchant_order_id": order.merchant_order_id,
                    "awb": getattr(shipment, "awb", "") or "",
                    "courier": getattr(shipment, "courier", "") or "",
                    "merchant_name": merchant.merchant_name if merchant else "",
                    "amount": str(order.order_amount),
                    "delivery_status": getattr(shipment, "status", "") or "",
                    "payment_state": order.payment_state,
                },
                issue_type="wrong_item",
                description=(
                    "I ordered the Tan Brown Derby shoes (UK size 9) but the box had a "
                    "black formal shoe in UK size 8. The bill inside also shows my order id, "
                    "so the wrong pair was packed against my order. I want the correct pair "
                    "or my money back."
                ),
                details=[
                    {"key": "received_item", "label": "What did you receive?", "value": "Black formal shoe, UK size 8 (ordered Tan Brown Derby, UK 9)"},
                    {"key": "box_condition", "label": "Box condition on arrival", "value": "Sealed pack, no visible damage"},
                ],
                status=CustomerIssue.STATUS_IN_PROGRESS,
            )
            CustomerIssue.objects.filter(pk=ticket.pk).update(created_at=now - timedelta(days=8))
            CustomerIssueMessage.objects.create(
                issue=ticket,
                sender=CustomerIssueMessage.SENDER_ADMIN,
                channel=CustomerIssueMessage.CHANNEL_CUSTOMER,
                body=(
                    "Sorry about the mix-up, Aarav. We checked with the seller and confirmed a "
                    "wrong pair was packed. A return pickup is arranged — please hand over the "
                    "black pair with the original box when our partner arrives."
                ),
            )
            CustomerIssueMessage.objects.create(
                issue=ticket,
                sender=CustomerIssueMessage.SENDER_MERCHANT,
                channel=CustomerIssueMessage.CHANNEL_MERCHANT,
                body=(
                    "Accepted issue: wrong item confirmed — a black UK 8 went out against this "
                    "order by mistake. Return accepted, please arrange the pickup."
                ),
            )
            CustomerIssueNote.objects.create(
                issue=ticket,
                note=(
                    "Return pickup arranged via Shiprocket; verify the goods when the parcel "
                    "reaches Jaipur before the refund is released."
                ),
            )
            self.stdout.write(f"  Created customer ticket {ticket.reference} (wrong_item, in_progress).")
        else:
            self.stdout.write("  Customer ticket already present — skipped.")

        merchant_issue_exists = False
        for issue in MerchantIssue.objects.filter(merchant_id=order.merchant_id):
            for entry in issue.orders or []:
                if str((entry or {}).get("merchant_order_id") or "") == DEMO_ORDER_ID:
                    merchant_issue_exists = True
                    break
            if merchant_issue_exists:
                break
        if not merchant_issue_exists:
            merchant_ticket = MerchantIssue.objects.create(
                merchant_id=order.merchant_id,
                merchant_name=merchant.merchant_name if merchant else "",
                merchant_email=merchant.merchant_email if merchant else "",
                issue_type="rto_return",
                orders=[
                    {
                        "order_id": order.merchant_order_id,
                        "merchant_order_id": order.merchant_order_id,
                        "awb": getattr(shipment, "awb", "") or "",
                        "courier": getattr(shipment, "courier", "") or "",
                        "delivery_status": getattr(shipment, "status", "") or "",
                        "payment_state": order.payment_state,
                    }
                ],
                description=(
                    "Customer received the wrong pair (black UK 8 instead of Tan Brown Derby UK 9). "
                    "I have accepted the return — return AWB SR0004417208 is in transit back to us. "
                    "Please hold the refund until I verify the returned goods."
                ),
                status=MerchantIssue.STATUS_IN_PROGRESS,
            )
            MerchantIssue.objects.filter(pk=merchant_ticket.pk).update(created_at=now - timedelta(days=7))
            MerchantIssueMessage.objects.create(
                issue=merchant_ticket,
                sender=MerchantIssueMessage.SENDER_ADMIN,
                body=(
                    "Noted. The refund for this order stays on hold until you verify the returned "
                    "pair. Please confirm here once the parcel reaches you."
                ),
            )
            MerchantIssueNote.objects.create(
                issue=merchant_ticket,
                note="Merchant accepted the wrong-item return; refund held pending goods verification.",
            )
            self.stdout.write(f"  Created merchant ticket {merchant_ticket.reference} (rto_return, in_progress).")
        else:
            self.stdout.write("  Merchant ticket already present — skipped.")

    def _verify_demo_presence(self, order):
        """Re-run the exact matching the order report page uses, and print what it will find."""
        refs = [
            value
            for value in (
                order.merchant_order_id,
                order.pa_order_id,
                getattr(order.shipment_id, "awb", ""),
            )
            if value
        ]
        customer_ids = list(
            CustomerIssue.objects.filter(order_ref__in=refs).values_list("id", flat=True)
        )
        issue_filter = Q()
        for value in (order.merchant_order_id, order.pa_order_id):
            if value:
                issue_filter |= Q(orders__icontains=f'"{value}"')
        merchant_ids = list(
            MerchantIssue.objects.filter(issue_filter, merchant_id=order.merchant_id).values_list("id", flat=True)
        )
        self.stdout.write(
            f"Verify: the report page matches customer tickets {customer_ids} "
            f"and merchant tickets {merchant_ids} for this order."
        )
