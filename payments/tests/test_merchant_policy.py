from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from payments.models import MerchantInfo


class MerchantPolicyTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-policy-key",
            merchant_salt="merchant-policy-salt",
            merchant_name="Acme Store",
            merchant_email="owner@example.com",
            merchant_phone="9876543210",
            merchant_address="Mumbai, Maharashtra",
            password="x" * 128,
        )
        self.raw_token = "policy-session-token"
        cache.set(f"merchant_{self.merchant.id}:{self.raw_token}", True, 600)
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {self.merchant.id}:{self.raw_token}"}
        self.url = reverse("merchant_policy")

    def _valid_payload(self):
        return {
            "return_policy": "Unused items in original packaging can be returned within 7 days of delivery.",
            "refund_policy": "Approved refunds are issued within 5 working days.",
            "refund_details": "Damaged item: full refund to source. Changed mind: store credit only.",
            "refund_methods": ["store credit", "cashback"],
        }

    def test_unauthenticated_requests_are_rejected(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        response = self.client.post(self.url, self._valid_payload(), content_type="application/json")
        self.assertEqual(response.status_code, 401)

    def test_get_returns_empty_defaults(self):
        response = self.client.get(self.url, **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"return_policy": "", "refund_policy": "", "refund_details": "", "refund_methods": []},
        )

    def test_post_rejects_missing_sections(self):
        for payload in ({}, {"return_policy": "x"}, {"refund_policy": "x"}, {"return_policy": "  ", "refund_policy": "y"}):
            response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
            self.assertEqual(response.status_code, 400)

    def test_post_rejects_overlong_text(self):
        payload = self._valid_payload()
        payload["refund_policy"] = "x" * 5001
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)

    def test_post_saves_split_sections_and_methods(self):
        response = self.client.post(self.url, self._valid_payload(), content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["return_policy"], "Unused items in original packaging can be returned within 7 days of delivery.")
        self.assertEqual(body["refund_methods"], ["store credit", "cashback"])

        self.merchant.refresh_from_db()
        self.assertEqual(self.merchant.refund_details, "Damaged item: full refund to source. Changed mind: store credit only.")
        self.assertEqual(self.merchant.refund_methods, ["store credit", "cashback"])

        fetched = self.client.get(self.url, **self.headers)
        self.assertEqual(fetched.json()["refund_methods"], ["store credit", "cashback"])

    def test_post_normalizes_methods(self):
        payload = self._valid_payload()
        payload["refund_methods"] = ["  cashback  ", "", "cashback", "  "]
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["refund_methods"], ["cashback"])
