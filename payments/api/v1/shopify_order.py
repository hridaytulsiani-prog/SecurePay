"""Shopify Notifications order webhook receiver (NEW, additive only).

POST /payments/v1/shopify-order-webhook/ with the raw `orders/create`
JSON from Settings > Notifications > Webhooks (format JSON).

Unlike the thank-you page (Liquid strips PII) and the pixel (sees only
id and totals), this server-to-server POST carries the full customer
record. Each delivery is stored raw as a ShopifyOrderEvent and the key
fields are printed to the server console.

Authentication is the per-webhook secret Shopify shows once at creation.
Set it as SHOPIFY_ORDER_WEBHOOK_SECRET. Shopify signs every delivery:
HMAC-SHA256 over the raw body, base64, in X-Shopify-Hmac-Sha256.
Local dev with no secret configured accepts and logs a warning.
"""
import base64
import hashlib
import hmac
import json
import logging

from django.conf import settings
from django.http import HttpResponseBadRequest, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from payments.api.v1.checkout_sessions import _client_ip
from payments.api.v1.shopify_pixel import _clean_ip
from payments.models import MerchantInfo, ShopifyOrderEvent, ShopifyStore


logger = logging.getLogger(__name__)


def _as_dict(value):
    return value if isinstance(value, dict) else {}


@method_decorator(csrf_exempt, name="dispatch")
class ShopifyOrderWebhookView(View):
    """Store one order-create delivery, log its customer fields, ack it."""

    def post(self, request, *args, **kwargs):
        raw = request.body
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        if not isinstance(payload, dict):
            return HttpResponseBadRequest("invalid json")

        secret = str(getattr(settings, "SHOPIFY_ORDER_WEBHOOK_SECRET", "") or "")
        if secret:
            sent = request.headers.get("X-Shopify-Hmac-Sha256", "")
            good = base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()
            if not sent or not hmac.compare_digest(sent, good):
                return JsonResponse({"ok": False, "error": "bad signature"}, status=401)
        else:
            print("[shopify-order] WARNING: no SHOPIFY_ORDER_WEBHOOK_SECRET set; accepting unsigned delivery")

        topic = request.headers.get("X-Shopify-Topic", "orders/create")[:64]
        shop = request.headers.get("X-Shopify-Shop-Domain", "")[:128]
        event = record_order(request, topic, shop, payload)
        return JsonResponse({"ok": True, "event_id": event.id})


def record_order(request, topic, shop, payload):
    """Store one order, log its customer fields and pre-warm the QR."""
    shop = str(shop or "").strip().lower()[:128]
    payload = {**payload, "_shop": shop}
    event = ShopifyOrderEvent.objects.create(
        topic=topic, shop_domain=shop, payload=payload, customer_ip=_clean_ip(request),
    )

    customer = _as_dict(payload.get("customer"))
    shipping = _as_dict(payload.get("shipping_address")) or _as_dict(payload.get("billing_address"))
    print("[shopify-order]", json.dumps({
        "id": event.id,
        "order": str(payload.get("name") or payload.get("order_number") or payload.get("id") or ""),
        "email": str(payload.get("email") or customer.get("email") or ""),
        "phone": str(payload.get("phone") or customer.get("phone") or shipping.get("phone") or ""),
        "name": str((customer.get("first_name") or "") + " " + (customer.get("last_name") or "")).strip(),
        "city": str(shipping.get("city") or ""),
        "pincode": str(shipping.get("zip") or ""),
        "total": str(payload.get("total_price") or ""),
    }))

    # Orders placed with the "Pay with EscroSafe" method: start the QR now, so it is
    # ready before the buyer clicks the button on the thank-you page. Never fails the ack.
    try:
        from payments.api.v1.shopify_start import order_pay_kind, prewarm_from_order_payload

        kind = order_pay_kind(payload)
        store = ShopifyStore.objects.select_related("merchant").filter(shop_domain=shop.strip().lower(), is_active=True).first() if shop else None
        if store is not None:
            merchant = store.merchant
            allowed = store.prewarm_enabled
        else:
            # Not a connected store: single-store fallback (setting, or ?merchant_key= on the URL).
            merchant_key = (
                str(request.GET.get("merchant_key") or "").strip()
                or str(getattr(settings, "SHOPIFY_FLOW_MERCHANT_KEY", "") or "")
            )
            merchant = MerchantInfo.objects.filter(merchant_key=merchant_key).first() if merchant_key else None
            allowed = True
        if kind == "cod" and not getattr(settings, "SHOPIFY_PREWARM_COD", True):
            allowed = False
        if kind and allowed and merchant is not None:
            prewarm_from_order_payload(request, merchant, payload)
    except Exception:
        logger.exception("[shopify-order] QR pre-warm failed for event %s", event.id)

    return event
