from django.test import SimpleTestCase, override_settings
from django.urls import reverse


@override_settings(GOKWIK_CART_WEBHOOK_SECRET="test-secret")
class GoKwikCartWebhookTests(SimpleTestCase):
    def post(self, key):
        return self.client.post(
            reverse("gokwik-cart-webhook"),
            data='{"customer": {"phone": "9999999999"}}',
            content_type="application/json",
            HTTP_X_API_KEY=key,
        )

    def test_logs_field_names_without_values(self):
        with self.assertLogs("payments.api.v1.gokwik_cart", "WARNING") as logs:
            self.assertEqual(self.post("test-secret").status_code, 200)
        self.assertIn("phone", logs.output[0])
        self.assertNotIn("9999999999", logs.output[0])

    def test_wrong_key_is_refused(self):
        self.assertEqual(self.post("wrong").status_code, 401)

    @override_settings(GOKWIK_CART_WEBHOOK_SECRET="")
    def test_refused_when_no_secret_configured(self):
        self.assertEqual(self.post("").status_code, 401)
