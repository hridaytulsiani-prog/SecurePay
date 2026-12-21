from django.db import models


class StoreHippoOrderEvent(models.Model):
    """Raw order payload from Advanced Settings > Webhooks.

    Server-to-server POST carrying the full order record: order id,
    amount, customer name, email, phone, addresses, line items. Stored
    raw so the start view can fill buyer fields the external-gateway
    redirect did not carry, and so the exact field names from the first
    live delivery can be read from the dashboard later.
    """

    id = models.AutoField(primary_key=True)
    topic = models.CharField(max_length=64, blank=True, default="")
    store = models.CharField(max_length=128, blank=True, default="")
    customer_ip = models.GenericIPAddressField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
