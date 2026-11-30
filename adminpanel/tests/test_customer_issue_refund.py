from decimal import Decimal
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase

from adminpanel.api.v1.customer_issue_views import AdminCustomerIssueDetailView
from adminpanel.models import CustomerIssue
from payments.models import MerchantInfo


User = get_user_model()


class CustomerIssueRefundDecisionTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("admin", password="password", is_staff=True)
        self.merchant = MerchantInfo.objects.create(
            merchant_key="merchant-refund-key",
            merchant_salt="merchant-refund-salt",
            merchant_name="Acme Store",
            merchant_email="owner@example.com",
            merchant_phone="9876543210",
            merchant_address="Mumbai, Maharashtra",
            password="x" * 128,
            return_policy="Unused items can be returned within 7 days.",
            refund_policy="Approved refunds go back to source.",
            refund_details="Damaged item: full refund to source.",
            refund_methods=["store credit", "cashback"],
        )
        self.issue = CustomerIssue.objects.create(
            customer_name="Kunal Singh",
            order_ref="ORD-REFUND-1",
            issue_type="refund",
            description="The jacket does not fit, I want a refund.",
            status=CustomerIssue.STATUS_NEW,
        )
        self.view = AdminCustomerIssueDetailView()

    def patch(self, data):
        request = SimpleNamespace(admin_user=self.admin, data=data)
        return self.view.patch(request, self.issue.id)

    def test_approve_records_decision_amount_and_method(self):
        response = self.patch({"refund_decision": "approved", "refund_amount": "499.00", "refund_method": "cashback"})
        self.assertEqual(response.status_code, 200)

        self.issue.refresh_from_db()
        self.assertEqual(self.issue.refund_decision, "approved")
        self.assertEqual(self.issue.refund_amount, Decimal("499.00"))
        self.assertEqual(self.issue.refund_method, "cashback")
        self.assertEqual(self.issue.status, CustomerIssue.STATUS_REFUND_APPROVED)
        self.assertIsNotNone(self.issue.refund_decided_at)

        body = response.data
        self.assertEqual(body["status"], "refund_approved")
        self.assertEqual(body["refund_amount"], "499.00")
        policy = body["merchant_policy"]
        self.assertEqual(policy["refund_methods"], ["store credit", "cashback"])
        self.assertIn("7 days", policy["return_policy"])

    def test_approve_requires_amount_and_method(self):
        self.assertEqual(self.patch({"refund_decision": "approved"}).status_code, 400)
        self.assertEqual(
            self.patch({"refund_decision": "approved", "refund_amount": "0", "refund_method": "cashback"}).status_code,
            400,
        )
        self.assertEqual(
            self.patch({"refund_decision": "approved", "refund_amount": "100", "refund_method": ""}).status_code, 400
        )
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.refund_decision, "")
        self.assertEqual(self.issue.status, CustomerIssue.STATUS_NEW)

    def test_approve_rejects_non_numeric_amount(self):
        response = self.patch({"refund_decision": "approved", "refund_amount": "lots", "refund_method": "cashback"})
        self.assertEqual(response.status_code, 400)

    def test_reject_needs_no_amount(self):
        response = self.patch({"refund_decision": "rejected"})
        self.assertEqual(response.status_code, 200)

        self.issue.refresh_from_db()
        self.assertEqual(self.issue.refund_decision, "rejected")
        self.assertEqual(self.issue.status, CustomerIssue.STATUS_REFUND_REJECTED)

    def test_unknown_decision_and_status_are_rejected(self):
        self.assertEqual(self.patch({"refund_decision": "maybe"}).status_code, 400)
        self.assertEqual(self.patch({"status": "archived"}).status_code, 400)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.status, CustomerIssue.STATUS_NEW)
