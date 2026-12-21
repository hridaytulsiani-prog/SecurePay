from django.db import models


class ShopifyStore(models.Model):
    """One connected Shopify store, linked to the EscroSafe merchant that owns it.

    Replaces the single-store setting and the ?merchant_key= in the webhook URL: the
    order webhook sends X-Shopify-Shop-Domain, which finds the merchant here. The
    access token is filled in later by the app install (OAuth) step.
    """

    id = models.AutoField(primary_key=True)
    merchant = models.ForeignKey("payments.MerchantInfo", on_delete=models.CASCADE, related_name="shopify_stores")
    # Lower-case "my-store.myshopify.com".
    shop_domain = models.CharField(max_length=128, unique=True)
    is_active = models.BooleanField(default=True)
    # Start the payment QR when an order is placed, before the buyer clicks Pay.
    prewarm_enabled = models.BooleanField(default=True)
    # Prepaid discount offered to COD buyers, as a percent of the items subtotal. 0 = only the
    # COD fee is waived (today's behaviour).
    prepaid_discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    # Filled by the app install (later step); empty while the store is connected by hand.
    access_token = models.CharField(max_length=255, blank=True, default="")
    installed_at = models.DateTimeField(null=True, blank=True)
    uninstalled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        self.shop_domain = str(self.shop_domain or "").strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.shop_domain
