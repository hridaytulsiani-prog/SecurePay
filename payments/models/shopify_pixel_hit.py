from django.db import models


class ShopifyPixelHit(models.Model):
    """One `checkout_completed` fire from the Customer events pixel.

    Lets `shopify-start` fill the Shopify order number when the thank-you
    button URL only carries the amount (blocks strip order/phone/email).
    Phone still comes from the buyer form: no pixel on Basic can read PII.
    """

    id = models.AutoField(primary_key=True)
    order_id = models.CharField(max_length=64, blank=True, default="")
    order_name = models.CharField(max_length=64, blank=True, default="")
    amount = models.CharField(max_length=32, blank=True, default="")
    currency = models.CharField(max_length=10, blank=True, default="")
    customer_ip = models.GenericIPAddressField(null=True, blank=True)
    customer_user_agent = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
