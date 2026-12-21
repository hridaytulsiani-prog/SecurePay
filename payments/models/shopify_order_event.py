from django.db import models


class ShopifyOrderEvent(models.Model):
    """Raw `orders/create` payload from Settings > Notifications > Webhooks.

    Unlike the thank-you page (Liquid strips PII) and the pixel (sees only
    id and totals), this server-to-server POST carries the full customer
    record: name, email, phone, addresses, line items, totals. Stored raw
    so the merchant dashboard can read anything from it later.
    """

    id = models.AutoField(primary_key=True)
    topic = models.CharField(max_length=64, blank=True, default="")
    shop_domain = models.CharField(max_length=128, blank=True, default="")
    customer_ip = models.GenericIPAddressField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
