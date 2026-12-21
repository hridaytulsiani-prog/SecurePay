"""Find the Shopify product page a buyer should return to after paying.

The orders/create webhook carries `order_status_url`, which is on the store's
own domain. Only that domain is used, so no buyer details are exposed.
"""
from urllib.parse import urlsplit

from django.conf import settings

from payments.api.v1.shopify_start import _norm_order
from payments.models import ShopifyOrderEvent


def store_products_url(session):
    """Return the store's all-products page for a Shopify session, else ""."""
    merchant_key = getattr(settings, "SHOPIFY_FLOW_MERCHANT_KEY", "")
    if not merchant_key or session.merchant_key != merchant_key:
        return ""
    order_id = _norm_order((session.order_snapshot or {}).get("order_id"))
    if not order_id:
        return ""
    for event in ShopifyOrderEvent.objects.order_by("-created_at")[:100]:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if _norm_order(payload.get("name")) != order_id:
            continue
        url = urlsplit(str(payload.get("order_status_url") or ""))
        if url.scheme == "https" and url.netloc:
            return f"https://{url.netloc}/collections/all"
        return ""
    return ""
