from decimal import Decimal

from django.core import mail
from django.test import TestCase

from payments.models import CustomerInfo, MerchantInfo, OrderInfo, PaymentNotification
from payments.services.order_paid_notify import send_order_paid_notifications


class OrderPaidNotifyTests(TestCase):
    def setUp(self):
        merchant = MerchantInfo.objects.create(
            merchant_key="mk", merchant_salt="salt", merchant_name="Test Store",
            merchant_email="store@example.com", merchant_phone="9999999999",
            merchant_address="Mumbai", password="x" * 128,
        )
        customer = CustomerInfo.objects.create(
            customer_name="Buyer", customer_email="", customer_phone="8888888888",
            customer_address="Pune 411001",
        )
        self.order = OrderInfo.objects.create(
            merchant=merchant, merchant_order_id="#1001", order_amount=Decimal("6.00"),
            order_currency="INR", customer_info=customer,
        )

    def test_mails_both_and_adds_dashboard_entry_once(self):
        send_order_paid_notifications(self.order, "buyer@example.com")
        send_order_paid_notifications(self.order, "buyer@example.com")
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["buyer@example.com", "store@example.com"])
        self.assertTrue(all(m.from_email.startswith("EscroSafe <") for m in mail.outbox))
        dashboard = PaymentNotification.objects.get(channel=PaymentNotification.CHANNEL_DASHBOARD)
        self.assertEqual(dashboard.title, "New order received")

    def test_missing_buyer_email_still_tells_merchant(self):
        send_order_paid_notifications(self.order)
        self.assertEqual([m.to for m in mail.outbox], [["store@example.com"]])
