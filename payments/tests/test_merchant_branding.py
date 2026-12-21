from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from payments.models import MerchantInfo


def make_merchant(key="merchant-brand-key", salt="merchant-brand-salt"):
    return MerchantInfo.objects.create(
        merchant_key=key,
        merchant_salt=salt,
        merchant_name="Acme Store",
        merchant_email="owner@example.com",
        merchant_phone="9876543210",
        merchant_address="Mumbai, Maharashtra",
        password="x" * 128,
    )


def auth_headers(merchant, token="brand-session-token"):
    cache.set(f"merchant_{merchant.id}:{token}", True, 600)
    return {"HTTP_AUTHORIZATION": f"Bearer {merchant.id}:{token}"}


class MerchantBrandingTests(TestCase):
    def setUp(self):
        self.merchant = make_merchant()
        self.headers = auth_headers(self.merchant)
        self.url = reverse("merchant_branding")

    def test_unauthenticated_requests_are_rejected(self):
        self.assertEqual(self.client.get(self.url).status_code, 401)
        response = self.client.post(
            self.url, {"button_text": "Pay now"}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 401)

    def test_get_returns_blank_fields_for_new_merchant(self):
        response = self.client.get(self.url, **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"button_text": "", "button_subtext": "", "button_color": "", "button_icon_url": "", "button_text_color": "", "button_subtext_color": "", "button_width": "", "button_logo": ""},
        )

    def test_post_saves_and_returns_with_defaults_filled(self):
        payload = {
            "button_text": "Pay securely",
            "button_subtext": "",
            "button_color": "#A0CE4F",
            "button_icon_url": "",
        }
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["button_text"], "Pay securely")
        self.assertEqual(body["button_subtext"], "Secure UPI payment, held until delivery")
        self.assertEqual(body["button_color"], "#a0ce4f")
        self.assertEqual(body["button_icon_url"], "")
        self.assertEqual(body["button_text_color"], "#173d38")
        self.assertEqual(body["button_subtext_color"], "#5b6f6a")
        self.assertEqual(body["button_width"], "full")
        self.assertEqual(body["button_logo"], "long")

        self.merchant.refresh_from_db()
        self.assertEqual(self.merchant.button_text, "Pay securely")
        self.assertEqual(self.merchant.button_color, "#a0ce4f")

    def test_post_rejects_bad_color(self):
        response = self.client.post(
            self.url, {"button_color": "red"}, content_type="application/json", **self.headers
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            self.url, {"button_color": "#12345"}, content_type="application/json", **self.headers
        )
        self.assertEqual(response.status_code, 400)

    def test_post_rejects_bad_width_and_logo(self):
        response = self.client.post(
            self.url, {"button_width": "wide"}, content_type="application/json", **self.headers
        )
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            self.url, {"button_logo": "tiny"}, content_type="application/json", **self.headers
        )
        self.assertEqual(response.status_code, 400)

    def test_post_saves_width_and_logo(self):
        response = self.client.post(
            self.url,
            {"button_width": "compact", "button_logo": "short"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["button_width"], "compact")
        self.assertEqual(response.json()["button_logo"], "short")

    def test_post_saves_custom_pixel_width(self):
        response = self.client.post(
            self.url,
            {"button_width": "360px"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["button_width"], "360px")
        response = self.client.post(
            self.url,
            {"button_width": "100px"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 400)

    def test_post_saves_no_logo(self):
        response = self.client.post(
            self.url,
            {"button_logo": "none"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["button_logo"], "none")

    def test_post_rejects_non_https_icon(self):
        response = self.client.post(
            self.url,
            {"button_icon_url": "http://example.com/logo.png"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 400)

    def test_post_accepts_https_icon(self):
        response = self.client.post(
            self.url,
            {"button_icon_url": "https://example.com/logo.png"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["button_icon_url"], "https://example.com/logo.png")


class ButtonConfigBrandingTests(TestCase):
    def setUp(self):
        self.merchant = make_merchant(key="merchant-config-key", salt="merchant-config-salt")
        self.url = reverse("button-config")

    def test_blank_branding_serves_defaults(self):
        response = self.client.get(self.url, {"merchant_key": self.merchant.merchant_key})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["button_text"], "Pay with EscroSafe")
        self.assertEqual(body["button_subtext"], "Secure UPI payment, held until delivery")
        self.assertEqual(body["button_color"], "#eef1f0")
        self.assertEqual(body["button_text_color"], "#173d38")
        self.assertEqual(body["button_subtext_color"], "#5b6f6a")
        self.assertEqual(body["button_width"], "full")
        self.assertEqual(body["button_logo"], "long")
        self.assertEqual(body["button_icon_url"], "")

    def test_saved_branding_overrides_defaults(self):
        self.merchant.button_text = "Pay securely"
        self.merchant.button_color = "#a0ce4f"
        self.merchant.save(update_fields=["button_text", "button_color"])
        response = self.client.get(self.url, {"merchant_key": self.merchant.merchant_key})
        body = response.json()
        self.assertEqual(body["button_text"], "Pay securely")
        self.assertEqual(body["button_color"], "#a0ce4f")
        self.assertEqual(body["button_subtext"], "Secure UPI payment, held until delivery")

    def test_missing_or_bad_key_rejected(self):
        self.assertEqual(self.client.get(self.url).status_code, 400)
        response = self.client.get(self.url, {"merchant_key": "nope"})
        self.assertEqual(response.status_code, 404)
