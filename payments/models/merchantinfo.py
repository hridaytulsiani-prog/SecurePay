# A registered merchant account. merchant_key/merchant_salt are used to sign
# hosted-checkout requests (see payments.auth.verify_merchant_auth_token);
# password is a sha512 hex digest, not a Django hasher (see merchant.v1.create_merchant).
from django.db import models

class MerchantInfo(models.Model):
    id = models.AutoField(primary_key=True)
    merchant_key = models.CharField(max_length=100, unique=True, null=False, blank=False)
    merchant_salt = models.CharField(max_length=100, unique=True, null=False, blank=False)
    merchant_name = models.CharField(max_length=100, null=False, blank=False)
    merchant_email = models.EmailField(null=False, blank=False)
    merchant_phone = models.CharField(max_length=15, null=False, blank=False)
    merchant_address = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    # username = models.CharField(max_length=100, null=False, blank=False)
    password = models.CharField(max_length=128, null=False, blank=False)
    courier_setup_completed = models.BooleanField(default=False)
    courier_preferences = models.JSONField(default=dict, blank=True)
    checkout_field_mapping = models.JSONField(default=dict, blank=True)
    return_policy = models.TextField(blank=True, default="")
    refund_policy = models.TextField(blank=True, default="")
    refund_details = models.TextField(blank=True, default="")
    refund_methods = models.JSONField(default=list, blank=True)
    button_text = models.CharField(max_length=40, blank=True, default="")
    button_subtext = models.CharField(max_length=80, blank=True, default="")
    button_color = models.CharField(max_length=7, blank=True, default="")
    button_icon_url = models.CharField(max_length=500, blank=True, default="")
    button_text_color = models.CharField(max_length=7, blank=True, default="")
    button_subtext_color = models.CharField(max_length=7, blank=True, default="")
    button_width = models.CharField(max_length=10, blank=True, default="")
    button_logo = models.CharField(max_length=10, blank=True, default="")
