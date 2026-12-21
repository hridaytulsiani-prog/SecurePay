from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from payments.adapters.omniware import OmniwareError
from payments.models import MerchantInfo, MerchantProviderProfile


@override_settings(DEBUG=True, PAYMENT_PROVIDER="mock_omniware")
class MerchantKycTests(TestCase):
    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-kyc-key",
            merchant_salt="merchant-kyc-salt",
            merchant_name="Acme Store",
            merchant_email="owner@example.com",
            merchant_phone="9876543210",
            merchant_address="Mumbai, Maharashtra",
            password="x" * 128,
        )
        self.raw_token = "kyc-session-token"
        cache.set(f"merchant_{self.merchant.id}:{self.raw_token}", True, 600)
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {self.merchant.id}-{self.raw_token}"}
        self.url = reverse("merchant_kyc")

    def _bank_payload(self):
        return {
            "vendor_name": "Acme Traders",
            "vendor_contact_email": "accounts@acme.test",
            "vendor_contact_num": "9876543210",
            "vendor_contact_address": "Mumbai",
            "vendor_pan": "ABCDE1234F",
            "settlement_method": "bank",
            "account_name": "Acme Traders",
            "account_number": "123456789012",
            "ifsc_code": "HDFC0001234",
            "bank_name": "HDFC Bank",
            "bank_branch": "Mumbai",
            "activate_bharat_qr": True,
            "aadhar_number": "123412341234",
        }

    def test_get_returns_merchant_defaults(self):
        response = self.client.get(self.url, **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "NOT_SUBMITTED")
        self.assertEqual(response.json()["defaults"]["vendor_name"], "Acme Store")

    def test_submit_masks_sensitive_values_and_mock_approve(self):
        response = self.client.post(self.url, self._bank_payload(), content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body["status"], "PENDING")
        self.assertEqual(body["details"]["account_number_masked"], "********9012")
        self.assertEqual(body["details"]["vendor_pan_masked"], "******234F")

        profile = MerchantProviderProfile.objects.get(merchant=self.merchant)
        stored = str(profile.provider_response)
        self.assertNotIn("123456789012", stored)
        self.assertNotIn("123412341234", stored)
        self.assertNotIn("ABCDE1234F", stored)

        approved = self.client.post(self.url, {"action": "mock_approve"}, content_type="application/json", **self.headers)
        self.assertEqual(approved.status_code, 200)
        self.assertEqual(approved.json()["status"], "APPROVED")

    def test_rejected_submission_can_be_resubmitted_with_upi(self):
        self.client.post(self.url, self._bank_payload(), content_type="application/json", **self.headers)
        rejected = self.client.post(self.url, {"action": "mock_reject"}, content_type="application/json", **self.headers)
        self.assertEqual(rejected.json()["status"], "REJECTED")
        payload = {
            "vendor_name": "Acme Traders",
            "vendor_contact_email": "accounts@acme.test",
            "vendor_contact_num": "9876543210",
            "vendor_contact_address": "Mumbai",
            "vendor_pan": "ABCDE1234F",
            "settlement_method": "upi",
            "upi_id": "acmetraders@hdfcbank",
            "activate_bharat_qr": False,
        }
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "PENDING")
        self.assertEqual(response.json()["details"]["upi_id_masked"], "ac*********@hdfcbank")

    def test_approved_submission_can_be_modified(self):
        self.client.post(self.url, self._bank_payload(), content_type="application/json", **self.headers)
        self.client.post(self.url, {"action": "mock_approve"}, content_type="application/json", **self.headers)

        payload = self._bank_payload()
        payload.update({
            "action": "modify",
            "account_number": "987654321098",
            "bank_branch": "Bengaluru",
        })
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "PENDING")
        self.assertEqual(response.json()["details"]["account_number_masked"], "********1098")
        self.assertEqual(response.json()["details"]["bank_branch"], "Bengaluru")

    def test_phone_number_prefixes_and_separators_are_accepted(self):
        for number in ["+91 98765 43210", "919876543210", "09876543210", "98765-43210", "98765 43210"]:
            payload = self._bank_payload()
            payload["vendor_contact_num"] = number
            response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
            self.assertEqual(response.status_code, 201, number)
            self.assertEqual(response.json()["details"]["vendor_contact_num"], "9876543210")
            MerchantProviderProfile.objects.filter(merchant=self.merchant).delete()

    def test_vendor_name_is_sanitized_for_omniware(self):
        payload = self._bank_payload()
        payload["vendor_name"] = "M/s Acme & Sons Pvt. Ltd."
        with patch("merchant.v1.kyc.add_vendor") as add_fn:
            add_fn.return_value = ({"api_key": "k"}, {"data": {"code": "SUCCESS", "account_id": "26", "message": "ok"}})
            with override_settings(DEBUG=True, PAYMENT_PROVIDER="omniware"):
                response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(add_fn.call_args[0][0]["vendor_name"], "M s Acme Sons Pvt Ltd")

    def test_account_name_is_sanitized_for_omniware(self):
        payload = self._bank_payload()
        payload["account_name"] = "Merchant-1002"
        with patch("merchant.v1.kyc.add_vendor") as add_fn:
            add_fn.return_value = ({"api_key": "k"}, {"data": {"code": "SUCCESS", "account_id": "26", "message": "ok"}})
            with override_settings(DEBUG=True, PAYMENT_PROVIDER="omniware"):
                response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(add_fn.call_args[0][0]["account_name"], "Merchant 1002")

    def test_bank_branch_is_required_for_bank_settlement(self):
        payload = self._bank_payload()
        payload["bank_branch"] = ""
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn("branch", response.json()["error"].lower())

    def test_non_mobile_number_is_rejected_with_guidance(self):
        payload = self._bank_payload()
        payload["vendor_contact_num"] = "1233211230"
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn("6, 7, 8 or 9", response.json()["error"])

    def test_invalid_pan_is_rejected(self):
        payload = self._bank_payload()
        payload["vendor_pan"] = "NOT-A-PAN"
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn("PAN", response.json()["error"])

    def test_pan_and_registered_address_are_required(self):
        payload = self._bank_payload()
        payload["vendor_pan"] = ""
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn("PAN", response.json()["error"])

        payload = self._bank_payload()
        payload["vendor_contact_address"] = ""
        response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn("address", response.json()["error"])


@override_settings(DEBUG=True, PAYMENT_PROVIDER="omniware")
class MerchantKycRealModeTests(TestCase):
    """Live-provider path with the Omniware adapter stubbed at the boundary.

    No HTTP is made: add_vendor / get_vendor_status / modify_vendor are
    replaced, so these tests prove how the view handles real gateway
    payloads and failures without touching Omniware.
    """

    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-kyc-real-key",
            merchant_salt="merchant-kyc-real-salt",
            merchant_name="Acme Store",
            merchant_email="owner@example.com",
            merchant_phone="9876543210",
            merchant_address="Mumbai, Maharashtra",
            password="x" * 128,
        )
        self.raw_token = "kyc-real-session-token"
        cache.set(f"merchant_{self.merchant.id}:{self.raw_token}", True, 600)
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {self.merchant.id}-{self.raw_token}"}
        self.url = reverse("merchant_kyc")

    def _bank_payload(self):
        return {
            "vendor_name": "Acme Traders",
            "vendor_contact_email": "accounts@acme.test",
            "vendor_contact_num": "9876543210",
            "vendor_contact_address": "Mumbai",
            "vendor_pan": "ABCDE1234F",
            "settlement_method": "bank",
            "account_name": "Acme Traders",
            "account_number": "123456789012",
            "ifsc_code": "HDFC0001234",
            "bank_name": "HDFC Bank",
            "bank_branch": "Mumbai",
        }

    def _submit(self, payload=None):
        with patch("merchant.v1.kyc.add_vendor") as add_fn:
            add_fn.return_value = ({"api_key": "k"}, {"data": {"code": "SUCCESS", "account_id": "26", "message": "Vendor is added Successfully"}})
            response = self.client.post(self.url, payload or self._bank_payload(), content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        return add_fn, response

    def test_submit_stores_pending_profile_with_account(self):
        add_fn, response = self._submit()
        self.assertEqual(response.json()["status"], "PENDING")
        self.assertFalse(response.json()["mock"])
        profile = MerchantProviderProfile.objects.get(merchant=self.merchant)
        self.assertEqual(profile.provider_account_id, "26")
        self.assertEqual(profile.vendor_status, MerchantProviderProfile.STATUS_PENDING)
        sent_payload = add_fn.call_args[0][0]
        self.assertTrue(sent_payload["vendor_code"])
        self.assertNotIn("account_id", sent_payload)

    def test_submit_existing_vendor_code_returns_conflict(self):
        with patch("merchant.v1.kyc.add_vendor") as add_fn:
            add_fn.side_effect = OmniwareError("Vendor code already exists")
            response = self.client.post(self.url, self._bank_payload(), content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn("already exists", response.json()["error"])

    def test_refresh_pending_keeps_pending_and_stores_qr(self):
        self._submit()
        with patch("merchant.v1.kyc.get_vendor_status") as status_fn:
            status_fn.return_value = (
                {"api_key": "k"},
                {"data": {"vendor_approved": "n", "qr_code": "data:image/png;base64,AAA", "bank_accounts": []}},
            )
            response = self.client.post(self.url, {"action": "refresh"}, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "PENDING")
        self.assertEqual(response.json()["qr_code"], "data:image/png;base64,AAA")

    def test_refresh_approved_enables_profile(self):
        self._submit()
        with patch("merchant.v1.kyc.get_vendor_status") as status_fn:
            status_fn.return_value = (
                {"api_key": "k"},
                {"data": {
                    "vendor_approved": "y",
                    "qr_code": "data:image/png;base64,BBB",
                    "bank_accounts": [{"account_id": 3288, "bank_approved": "y"}],
                }},
            )
            response = self.client.post(self.url, {"action": "refresh"}, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "APPROVED")
        self.assertEqual(body["provider_account_id"], "3288")
        self.assertEqual(body["vendor_approved"], "y")
        self.assertEqual(body["bank_approved"], "y")

    def test_refresh_disapproved_after_approval_marks_rejected(self):
        self._submit()
        with patch("merchant.v1.kyc.get_vendor_status") as status_fn:
            status_fn.return_value = ({"api_key": "k"}, {"data": {"vendor_approved": "y", "bank_accounts": []}})
            self.client.post(self.url, {"action": "refresh"}, content_type="application/json", **self.headers)
            status_fn.return_value = ({"api_key": "k"}, {"data": {"vendor_approved": "n", "bank_accounts": []}})
            response = self.client.post(self.url, {"action": "refresh"}, content_type="application/json", **self.headers)
        self.assertEqual(response.json()["status"], "REJECTED")

    def test_modify_sends_account_id_and_returns_to_pending(self):
        self._submit()
        with patch("merchant.v1.kyc.get_vendor_status") as status_fn:
            status_fn.return_value = ({"api_key": "k"}, {"data": {"vendor_approved": "y", "bank_accounts": []}})
            self.client.post(self.url, {"action": "refresh"}, content_type="application/json", **self.headers)
        payload = self._bank_payload()
        payload.update({"action": "modify", "bank_branch": "Bengaluru"})
        with patch("merchant.v1.kyc.modify_vendor") as modify_fn:
            modify_fn.return_value = ({"api_key": "k"}, {"data": {"code": "SUCCESS", "message": " Vendor Details Updated Successfully"}})
            response = self.client.post(self.url, payload, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "PENDING")
        sent_payload = modify_fn.call_args[0][0]
        self.assertEqual(sent_payload["account_id"], "26")
        self.assertEqual(sent_payload["bank_branch"], "Bengaluru")

    def test_mock_controls_are_disabled_in_real_mode(self):
        response = self.client.post(self.url, {"action": "mock_approve"}, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 403)


@override_settings(
    DEBUG=True,
    PAYMENT_PROVIDER="omniware",
    OMNIWARE_KYC_TO="support@omniware.in",
    OMNIWARE_KYC_CC="rohith@example.com",
)
class MerchantKycMailTests(TestCase):
    """The approval mail is the step that unblocks Omniware vendor review."""

    def setUp(self):
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-kyc-mail-key",
            merchant_salt="merchant-kyc-mail-salt",
            merchant_name="Acme Store",
            merchant_email="owner@example.com",
            merchant_phone="9876543210",
            merchant_address="Mumbai, Maharashtra",
            password="x" * 128,
        )
        self.raw_token = "kyc-mail-session-token"
        cache.set(f"merchant_{self.merchant.id}:{self.raw_token}", True, 600)
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {self.merchant.id}-{self.raw_token}"}
        self.url = reverse("merchant_kyc")

    def _bank_payload(self):
        return {
            "vendor_name": "Acme Traders",
            "vendor_contact_email": "accounts@acme.test",
            "vendor_contact_num": "9876543210",
            "vendor_contact_address": "Mumbai",
            "vendor_pan": "ABCDE1234F",
            "settlement_method": "bank",
            "account_name": "Acme Traders",
            "account_number": "123456789012",
            "ifsc_code": "HDFC0001234",
            "bank_name": "HDFC Bank",
            "bank_branch": "Mumbai",
        }

    def _submit(self, payload=None):
        with patch("merchant.v1.kyc.add_vendor") as add_fn:
            add_fn.return_value = ({"api_key": "k"}, {"data": {"code": "SUCCESS", "account_id": "26", "message": "Vendor is added Successfully"}})
            response = self.client.post(self.url, payload or self._bank_payload(), content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        return response

    def test_submit_sends_complete_kyc_mail(self):
        response = self._submit()
        profile = MerchantProviderProfile.objects.get(merchant=self.merchant)

        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["support@omniware.in"])
        self.assertEqual(sent.cc, ["rohith@example.com"])
        self.assertIn(profile.vendor_code, sent.subject)
        # Complete KYC: the mail carries the full values the stored
        # profile record deliberately masks.
        self.assertIn("ABCDE1234F", sent.body)
        self.assertIn("123456789012", sent.body)
        self.assertIn("Acme Traders", sent.body)
        self.assertNotIn("123456789012", str(profile.provider_response))

        kyc_email = response.json()["kyc_email"]
        self.assertEqual(kyc_email["status"], "sent")
        self.assertNotIn("warning", response.json())

    def test_mail_failure_does_not_fail_submit(self):
        with patch("merchant.v1.kyc_mail.EmailMessage") as mail_cls:
            mail_cls.side_effect = Exception("smtp down")
            with patch("merchant.v1.kyc.add_vendor") as add_fn:
                add_fn.return_value = ({"api_key": "k"}, {"data": {"code": "SUCCESS", "account_id": "26"}})
                response = self.client.post(self.url, self._bank_payload(), content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["status"], "PENDING")
        self.assertEqual(response.json()["kyc_email"]["status"], "failed")
        self.assertIn("warning", response.json())

    def test_resend_sends_again_with_full_fields(self):
        self._submit()
        self.assertEqual(len(mail.outbox), 1)
        response = self.client.post(
            self.url,
            {**self._bank_payload(), "action": "resend_kyc_email"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(response.json()["kyc_email"]["status"], "sent")

    def test_resend_needs_full_fields(self):
        self._submit()
        response = self.client.post(self.url, {"action": "resend_kyc_email"}, content_type="application/json", **self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 1)

    def test_resend_blocked_when_approved(self):
        self._submit()
        MerchantProviderProfile.objects.filter(merchant=self.merchant).update(
            vendor_status=MerchantProviderProfile.STATUS_APPROVED,
        )
        response = self.client.post(
            self.url,
            {**self._bank_payload(), "action": "resend_kyc_email"},
            content_type="application/json",
            **self.headers,
        )
        self.assertEqual(response.status_code, 409)
