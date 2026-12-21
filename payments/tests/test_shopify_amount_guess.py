from decimal import Decimal

from django.test import RequestFactory, TestCase
from django.utils import timezone

from payments.api.v1.shopify_start import _find_event_by_amount_ip
from payments.models import CustomerInfo, MerchantInfo, OrderInfo, ShopifyOrderEvent


class ShopifyAmountGuessTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="mk", merchant_salt="salt", merchant_name="Store",
            merchant_email="store@example.com", merchant_phone="9999999999",
            merchant_address="Mumbai", password="x" * 128,
        )
        self.request = RequestFactory().get("/")

    def _event(self, name, age_seconds=0):
        event = ShopifyOrderEvent.objects.create(
            topic="orders/create", payload={"name": name, "total_price": "2.00"},
        )
        ShopifyOrderEvent.objects.filter(pk=event.pk).update(
            created_at=timezone.now() - timezone.timedelta(seconds=age_seconds)
        )

    def _guess(self):
        return _find_event_by_amount_ip(self.request, "2.00", self.merchant)[0]

    def test_skips_paid_order(self):
        customer = CustomerInfo.objects.create(customer_phone="8888888888")
        OrderInfo.objects.create(
            merchant=self.merchant, merchant_order_id="#1047", order_amount=Decimal("2.00"),
            order_status="paid", customer_info=customer,
        )
        self._event("#1047")
        self.assertIsNone(self._guess())

    def test_skips_old_order_and_takes_fresh_one(self):
        self._event("#1046", age_seconds=600)
        self.assertIsNone(self._guess())
        self._event("#1048")
        self.assertEqual(self._guess(), "#1048")
