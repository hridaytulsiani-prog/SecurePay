from django.db import models


class WixOrderEvent(models.Model):
    """Raw order payload from a Wix site (order-created event).

    Server-to-server POST carrying the full order record: order id,
    amount, buyer name, email, phone, addresses, line items. Stored
    raw so the start view can fill buyer fields the thank-you button
    did not carry, and so the exact field names from the first live
    delivery can be read from the dashboard later.
    """

    id = models.AutoField(primary_key=True)
    topic = models.CharField(max_length=64, blank=True, default="")
    site = models.CharField(max_length=128, blank=True, default="")
    customer_ip = models.GenericIPAddressField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
