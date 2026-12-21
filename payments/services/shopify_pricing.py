"""Prepaid price for a Shopify COD order: total - shipping - prepaid discount.

On these stores the Shopify shipping charge is the COD charge, so a prepaid
buyer does not pay it. Off until SHOPIFY_PREPAID_DISCOUNT_PERCENT is set, and
applies only to the merchant in SHOPIFY_FLOW_MERCHANT_KEY. A store connected
through the Shopify app always uses these rules, with its own discount.
The discount applies to the order subtotal (products).
"""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.conf import settings

from payments.models import ShopifyOrderEvent, ShopifyStore


ZERO = Decimal("0")


def _money(value):
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return ZERO
    return number if number.is_finite() and number > 0 else ZERO


def _app_stores(merchant):
    """Stores this merchant connected through the Shopify app."""
    if merchant is None:
        return ShopifyStore.objects.none()
    return ShopifyStore.objects.filter(merchant=merchant, is_active=True, installed_at__isnull=False)


def _percent(payload):
    shop = str(payload.get("_shop") or "")
    store = ShopifyStore.objects.filter(shop_domain=shop, is_active=True, installed_at__isnull=False).first() if shop else None
    value = store.prepaid_discount_percent if store else getattr(settings, "SHOPIFY_PREPAID_DISCOUNT_PERCENT", "")
    percent = _money(value)
    return percent if percent < 100 else ZERO


def pricing_applies(merchant):
    if _app_stores(merchant).exists():
        return True
    key = getattr(settings, "SHOPIFY_FLOW_MERCHANT_KEY", "")
    return bool(key) and getattr(merchant, "merchant_key", "") == key and bool(_percent({}))


def prepaid_amount(payload):
    """Return the amount to charge for one order payload, else None."""
    total = _money(payload.get("total_price"))
    if not total:
        return None
    shipping = sum(
        (_money(line.get("price")) for line in payload.get("shipping_lines") or [] if isinstance(line, dict)),
        ZERO,
    )
    subtotal = _money(payload.get("subtotal_price")) or total - shipping
    discount = (subtotal * _percent(payload) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    pay = total - shipping - discount
    return pay if pay > 0 else None


def find_order_payload(order_id, merchant=None):
    """Return the newest stored payload for this order number, else None."""
    wanted = str(order_id or "").strip().lstrip("#")
    if not wanted:
        return None
    events = ShopifyOrderEvent.objects.order_by("-created_at")
    shops = list(_app_stores(merchant).values_list("shop_domain", flat=True))
    if shops:
        # Order numbers repeat across stores, so look only in this merchant's.
        events = events.filter(shop_domain__in=shops)
    for event in events[:100]:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if str(payload.get("name") or "").strip().lstrip("#") == wanted:
            return payload
    return None
