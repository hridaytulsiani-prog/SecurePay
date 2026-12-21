from django.conf import settings
from django.db import models


class AdminUserRole(models.Model):
    ROLE_OWNER = "owner"
    ROLE_OPERATIONS = "operations"
    ROLE_AUDITOR = "auditor"

    ROLE_CHOICES = [
        (ROLE_OWNER, "Owner"),
        (ROLE_OPERATIONS, "Operations Manager"),
        (ROLE_AUDITOR, "Auditor / Viewer"),
    ]

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="admin_role")
    role = models.CharField(max_length=30, choices=ROLE_CHOICES, default=ROLE_OPERATIONS)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_user_role"

    def __str__(self):
        return f"{self.user_id} - {self.role}"


class AdminUserAccessPolicy(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="admin_access_policy")
    access_rules = models.JSONField(default=dict, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_user_access_policy"

    def __str__(self):
        return f"{self.user_id} access policy"


class ContactMessage(models.Model):
    """A message sent through the public "Get in touch" form on the customer page.

    Stored here so the top-level (owner) admin can read and follow up on every
    message from the admin app's "Messages" page.
    """

    STATUS_NEW = "new"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"

    STATUS_CHOICES = [
        (STATUS_NEW, "New"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_RESOLVED, "Resolved"),
    ]

    SOURCE_CUSTOMER = "customer"
    SOURCE_MERCHANT = "merchant"
    SOURCE_CHOICES = [
        (SOURCE_CUSTOMER, "Customer"),
        (SOURCE_MERCHANT, "Merchant"),
    ]

    # Which public form the message came from: the customer page ("Get in touch")
    # or the merchant site's landing page ("Still have a question?").
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_CUSTOMER, db_index=True)
    # Topic picked on the merchant form (empty for customer messages).
    topic = models.CharField(max_length=80, blank=True)
    name = models.CharField(max_length=120)
    email = models.EmailField()
    order_id = models.CharField(max_length=64, blank=True)
    message = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_NEW, db_index=True)
    internal_note = models.TextField(blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    handled_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    # Optional photo proof attached to return/refund requests from the customer form.
    attachment = models.FileField(upload_to="contact_messages/", null=True, blank=True)

    # --- "Book a call" requests from the merchant landing page ---
    KIND_MESSAGE = "message"
    KIND_CALL = "call"
    KIND_CHOICES = [
        (KIND_MESSAGE, "Message"),
        (KIND_CALL, "Call request"),
    ]
    CALL_REQUESTED = "requested"
    CALL_CONFIRMED = "confirmed"
    CALL_COMPLETED = "completed"
    CALL_NO_SHOW = "no_show"
    CALL_CANCELLED = "cancelled"
    CALL_STATUS_CHOICES = [
        (CALL_REQUESTED, "Requested"),
        (CALL_CONFIRMED, "Confirmed"),
        (CALL_COMPLETED, "Completed"),
        (CALL_NO_SHOW, "No show"),
        (CALL_CANCELLED, "Cancelled"),
    ]
    SLOT_MORNING = "morning"
    SLOT_AFTERNOON = "afternoon"
    SLOT_EVENING = "evening"
    SLOT_CHOICES = [
        (SLOT_MORNING, "Morning (10am - 1pm IST)"),
        (SLOT_AFTERNOON, "Afternoon (2pm - 5pm IST)"),
        (SLOT_EVENING, "Evening (5pm - 8pm IST)"),
    ]

    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_MESSAGE, db_index=True)
    phone = models.CharField(max_length=20, blank=True)
    business_name = models.CharField(max_length=160, blank=True)
    preferred_date = models.DateField(null=True, blank=True)
    # Older requests picked a window (preferred_slot); new ones pick an exact time (preferred_time, India time).
    preferred_slot = models.CharField(max_length=20, choices=SLOT_CHOICES, blank=True)
    preferred_time = models.TimeField(null=True, blank=True)
    call_status = models.CharField(max_length=20, choices=CALL_STATUS_CHOICES, blank=True, db_index=True)
    # Final time agreed by the admin when confirming (stored in UTC, shown as IST).
    call_at = models.DateTimeField(null=True, blank=True)
    meet_link = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_contact_message"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.name} <{self.email}> ({self.status})"


class ContactReply(models.Model):
    """An email reply an admin sent to a ContactMessage from the admin app."""

    message = models.ForeignKey(ContactMessage, on_delete=models.CASCADE, related_name="replies")
    subject = models.CharField(max_length=200)
    body = models.TextField()
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "admin_contact_reply"
        ordering = ["-sent_at", "-id"]

    def __str__(self):
        return f"Reply to message {self.message_id} at {self.sent_at}"


class MerchantIssue(models.Model):
    """An issue a logged-in merchant raised from the merchant dashboard about one or more of their orders.

    Examples: an order the courier delivered but EscroSafe still shows differently, or a delivered order whose
    payment is delayed. The owner admin reads these in the admin app under "Merchant issues", changes the status
    and writes a response the merchant can read on their Support page.
    """

    STATUS_NEW = "new"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"
    STATUS_CHOICES = [
        (STATUS_NEW, "New"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_RESOLVED, "Resolved"),
    ]

    # Keep in sync with ISSUE_TYPES in securepay_client/src/utils/issueTypes.js and securepay-admin.
    ISSUE_TYPE_CHOICES = [
        ("status_mismatch", "Delivered, but a different status is shown"),
        ("payment_delayed", "Delivered, but payment is delayed"),
        ("payment_missing", "Payment not received or wrong amount"),
        ("tracking_stuck", "Tracking is not updating"),
        ("rto_return", "Return or RTO not reflected"),
        ("customer_dispute", "Customer says the order was not delivered"),
        ("other", "Something else"),
    ]

    merchant_id = models.IntegerField(db_index=True)
    merchant_name = models.CharField(max_length=100, blank=True)
    merchant_email = models.EmailField(blank=True)
    issue_type = models.CharField(max_length=40, choices=ISSUE_TYPE_CHOICES, db_index=True)
    # The orders the merchant ticked: a list of {"order_id", "merchant_order_id", "awb", "courier",
    # "delivery_status", "payment_state"} captured when the issue was raised.
    orders = models.JSONField(default=list, blank=True)
    description = models.TextField()
    # Auto-generated when the ticket is raised: {merchant_order_id: report} with what the merchant saw on their
    # dashboard, what our system and the tracking source show, the customer's enquiries and the automatic findings.
    report = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_NEW, db_index=True)
    # Written by the admin; shown to the merchant on their Support page.
    admin_response = models.TextField(blank=True)
    # Written by the admin; never shown to the merchant.
    internal_note = models.TextField(blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    handled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_merchant_issue"
        ordering = ["-created_at", "-id"]

    @property
    def reference(self):
        return f"ISS-{self.id:05d}"

    def __str__(self):
        return f"{self.reference} {self.merchant_name} ({self.issue_type}, {self.status})"


class MerchantIssueMessage(models.Model):
    """One message in the conversation on a MerchantIssue (shown like a chat on both sides).

    The merchant's first message is the description they wrote when raising the issue. After that the merchant and
    the EscroSafe team (admin) write to each other from the merchant's Support page and the admin app.
    """

    SENDER_MERCHANT = "merchant"
    SENDER_ADMIN = "admin"
    SENDER_CHOICES = [
        (SENDER_MERCHANT, "Merchant"),
        (SENDER_ADMIN, "EscroSafe"),
    ]

    issue = models.ForeignKey(MerchantIssue, on_delete=models.CASCADE, related_name="messages")
    sender = models.CharField(max_length=20, choices=SENDER_CHOICES, db_index=True)
    body = models.TextField()
    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "admin_merchant_issue_message"
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.issue_id} {self.sender} at {self.created_at}"


class MerchantIssueNote(models.Model):
    """An internal note an admin left on a MerchantIssue. Notes are only ever shown in the admin app, never to the merchant."""

    issue = models.ForeignKey(MerchantIssue, on_delete=models.CASCADE, related_name="notes")
    note = models.TextField()
    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "admin_merchant_issue_note"
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"Note on issue {self.issue_id} at {self.created_at}"


class CustomerIssue(models.Model):
    """A ticket about one order raised on behalf of a customer (for example "I did not receive this order").

    Same shape as MerchantIssue: a reference (CIS-00001), a status, a chat between the customer and EscroSafe and
    internal notes only admins see. For now tickets are created from the admin app's "Customer issues" test form;
    the customer page can post here later.
    """

    STATUS_NEW = "new"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"
    STATUS_NEW = "new"
    STATUS_IN_PROGRESS = "in_progress"
    STATUS_RESOLVED = "resolved"
    STATUS_REFUND_APPROVED = "refund_approved"
    STATUS_REFUNDED = "refunded"
    STATUS_REFUND_REJECTED = "refund_rejected"
    STATUS_CHOICES = [
        (STATUS_NEW, "New"),
        (STATUS_IN_PROGRESS, "In progress"),
        (STATUS_RESOLVED, "Resolved"),
        (STATUS_REFUND_APPROVED, "Refund approved"),
        (STATUS_REFUNDED, "Refunded"),
        (STATUS_REFUND_REJECTED, "Refund rejected"),
    ]

    # Keep in sync with ISSUE_TYPES in securepay-admin/src/pages/CustomerIssuesPage.jsx.
    ISSUE_TYPE_CHOICES = [
        ("not_received", "Order marked delivered but not received"),
        ("wrong_item", "Received a wrong item"),
        ("damaged", "Received a damaged item"),
        ("delayed", "Order is delayed"),
        ("refund", "Refund problem"),
        ("other", "Something else"),
    ]

    customer_name = models.CharField(max_length=120)
    customer_phone = models.CharField(max_length=30, blank=True)
    customer_email = models.EmailField(blank=True)
    # What the customer typed: an order ID or an AWB number.
    order_ref = models.CharField(max_length=80, db_index=True)
    # Filled in when the order was found: {merchant_order_id, awb, courier, merchant_name, amount, delivery_status,
    # payment_state}. Empty when no order matches what the customer typed.
    order = models.JSONField(default=dict, blank=True)
    issue_type = models.CharField(max_length=40, choices=ISSUE_TYPE_CHOICES, db_index=True)
    description = models.TextField()
    # The extra questions the customer answered for this kind of problem: [{"key", "label", "value"}].
    details = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_NEW, db_index=True)
    # Admin's refund call on this ticket, recorded from the refund decision panel.
    refund_decision = models.CharField(
        max_length=10, choices=[("approved", "Approved"), ("rejected", "Rejected")], blank=True, default=""
    )
    refund_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    refund_method = models.CharField(max_length=80, blank=True, default="")
    refund_decided_at = models.DateTimeField(null=True, blank=True)
    # Where it came from: the public customer form records the visitor's IP (to limit spam); the admin test form leaves it empty.
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    handled_at = models.DateTimeField(null=True, blank=True)
    # Merchant's verdict on a returned item after the return shipment arrives.
    return_verified = models.BooleanField(default=False, db_index=True)
    return_verdict = models.CharField(
        max_length=16, choices=[("correct", "Correct item"), ("incorrect", "Incorrect item")], blank=True, default=""
    )
    return_verified_at = models.DateTimeField(null=True, blank=True)
    # The admin inbox uses this to show a red dot only for merchant messages
    # that arrived after the conversation was last opened.
    merchant_messages_read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_customer_issue"
        ordering = ["-created_at", "-id"]

    @property
    def reference(self):
        return f"CIS-{self.id:05d}"

    def __str__(self):
        return f"{self.reference} {self.customer_name} ({self.issue_type}, {self.status})"


class CustomerIssueMessage(models.Model):
    """One message in the chat on a CustomerIssue (the customer's words, or an EscroSafe reply)."""

    SENDER_CUSTOMER = "customer"
    SENDER_ADMIN = "admin"
    SENDER_MERCHANT = "merchant"
    SENDER_CHOICES = [
        (SENDER_CUSTOMER, "Customer"),
        (SENDER_ADMIN, "EscroSafe"),
        (SENDER_MERCHANT, "Merchant"),
    ]
    CHANNEL_CUSTOMER = "customer"
    CHANNEL_MERCHANT = "merchant"
    CHANNEL_CHOICES = [
        (CHANNEL_CUSTOMER, "Customer conversation"),
        (CHANNEL_MERCHANT, "Merchant conversation"),
    ]

    issue = models.ForeignKey(CustomerIssue, on_delete=models.CASCADE, related_name="messages")
    sender = models.CharField(max_length=20, choices=SENDER_CHOICES, db_index=True)
    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES, default=CHANNEL_CUSTOMER, db_index=True)
    body = models.TextField()
    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "admin_customer_issue_message"
        ordering = ["created_at", "id"]


def customer_issue_message_upload_path(instance, filename):
    """Store reply files under random names so their URLs cannot be guessed."""
    import os
    import uuid

    return f"customer_issue_messages/{uuid.uuid4().hex}{os.path.splitext(filename)[1].lower()}"


class CustomerIssueMessageAttachment(models.Model):
    message = models.ForeignKey(CustomerIssueMessage, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=customer_issue_message_upload_path)
    original_name = models.CharField(max_length=200, blank=True)
    content_type = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "admin_customer_issue_message_attachment"
        ordering = ["created_at", "id"]


class CustomerIssueNote(models.Model):
    """An internal note an admin left on a CustomerIssue. Only ever shown in the admin app."""

    issue = models.ForeignKey(CustomerIssue, on_delete=models.CASCADE, related_name="notes")
    note = models.TextField()
    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "admin_customer_issue_note"
        ordering = ["created_at", "id"]


def customer_issue_upload_path(instance, filename):
    """Random file names, so a photo's address cannot be guessed from the customer's own file name."""
    import os
    import uuid

    return f"customer_issues/{uuid.uuid4().hex}{os.path.splitext(filename)[1].lower()}"


class CustomerIssueAttachment(models.Model):
    """A photo the customer uploaded with a CustomerIssue (for example the damaged item)."""

    issue = models.ForeignKey(CustomerIssue, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=customer_issue_upload_path)
    original_name = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "admin_customer_issue_attachment"
        ordering = ["created_at", "id"]


class MerchantRiskProfile(models.Model):
    """Persisted delivery score and admin-enforced access state for a merchant."""

    ACCESS_ACTIVE = "active"
    ACCESS_TEMPORARY = "temporary_block"
    ACCESS_PERMANENT = "permanent_block"
    ACCESS_CHOICES = [
        (ACCESS_ACTIVE, "Active"),
        (ACCESS_TEMPORARY, "Temporarily blocked"),
        (ACCESS_PERMANENT, "Permanently blocked"),
    ]

    merchant = models.OneToOneField(
        "payments.MerchantInfo",
        on_delete=models.CASCADE,
        related_name="risk_profile",
    )
    success_rate = models.DecimalField(max_digits=5, decimal_places=2, default=100)
    total_orders = models.PositiveIntegerField(default=0)
    scored_orders = models.PositiveIntegerField(default=0)
    delivered_orders = models.PositiveIntegerField(default=0)
    successful_orders = models.PositiveIntegerField(default=0)
    unsuccessful_orders = models.PositiveIntegerField(default=0)
    pending_orders = models.PositiveIntegerField(default=0)
    excluded_orders = models.PositiveIntegerField(default=0)
    delivered_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    settled_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    score_updated_at = models.DateTimeField(null=True, blank=True)
    access_status = models.CharField(max_length=24, choices=ACCESS_CHOICES, default=ACCESS_ACTIVE, db_index=True)
    blocked_until = models.DateTimeField(null=True, blank=True)
    block_reason = models.TextField(blank=True)
    blocked_at = models.DateTimeField(null=True, blank=True)
    blocked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_merchant_risk_profile"
        ordering = ["success_rate", "merchant_id"]

    def currently_blocked(self, *, now=None):
        """Return whether access is blocked, reopening expired temporary blocks."""
        from django.utils import timezone

        if self.access_status == self.ACCESS_PERMANENT:
            return True
        if self.access_status != self.ACCESS_TEMPORARY:
            return False
        now = now or timezone.now()
        if self.blocked_until and self.blocked_until > now:
            return True
        self.access_status = self.ACCESS_ACTIVE
        self.blocked_until = None
        self.block_reason = ""
        self.blocked_at = None
        self.blocked_by = None
        self.save(update_fields=[
            "access_status", "blocked_until", "block_reason", "blocked_at", "blocked_by", "updated_at",
        ])
        return False


class CustomerRiskProfile(models.Model):
    """Persisted repeat-customer order quality score used for admin review."""

    customer = models.OneToOneField(
        "payments.CustomerInfo",
        on_delete=models.CASCADE,
        related_name="risk_profile",
    )
    success_rate = models.DecimalField(max_digits=5, decimal_places=2, default=100)
    total_orders = models.PositiveIntegerField(default=0)
    assessed_orders = models.PositiveIntegerField(default=0)
    clean_orders = models.PositiveIntegerField(default=0)
    problem_orders = models.PositiveIntegerField(default=0)
    issue_count = models.PositiveIntegerField(default=0)
    pending_orders = models.PositiveIntegerField(default=0)
    score_updated_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_customer_risk_profile"
        ordering = ["success_rate", "-problem_orders", "customer_id"]

    def __str__(self):
        return f"Customer {self.customer_id}: {self.success_rate}%"


class HighValueDecisionReview(models.Model):
    """Owner approval required before a high-value refund/release is staged."""

    STATUS_PENDING = "PENDING"
    STATUS_APPROVED = "APPROVED"
    STATUS_REJECTED = "REJECTED"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending owner review"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    ]
    DECISION_RELEASE = "RELEASE"
    DECISION_REFUND = "REFUND"
    DECISION_CHOICES = [
        (DECISION_RELEASE, "Release"),
        (DECISION_REFUND, "Refund"),
    ]

    id = models.BigAutoField(primary_key=True)
    protected_order = models.ForeignKey(
        "payments.PAProtectedOrder",
        on_delete=models.CASCADE,
        related_name="owner_decision_reviews",
    )
    issue = models.ForeignKey(
        "MerchantIssue",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="owner_decision_reviews",
    )
    decision = models.CharField(max_length=16, choices=DECISION_CHOICES)
    amount_minor = models.PositiveIntegerField()
    currency = models.CharField(max_length=10, default="INR")
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="high_value_reviews_requested",
    )
    assigned_owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="high_value_reviews_assigned",
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="high_value_reviews_completed",
    )
    reviewer_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_high_value_decision_review"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=("assigned_owner", "status", "created_at"), name="admin_hv_owner_status_idx"),
            models.Index(fields=("protected_order", "status"), name="admin_hv_order_status_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("protected_order",),
                condition=models.Q(status="PENDING"),
                name="admin_hv_one_pending_review",
            )
        ]
