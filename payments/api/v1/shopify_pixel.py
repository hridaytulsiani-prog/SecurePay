"""Shopify Customer Events pixel collector (NEW, additive only).

POST /payments/v1/shopify-pixel-collect/ with JSON like:
    {"order_id": "1234567890", "order_name": "#1001",
     "amount": "199.00", "currency": "INR"}

The pixel (`checkout_completed` in Settings > Customer events) POSTs the
order id and totals here because thank-you page blocks strip Liquid PII.
Each hit is stored as a ShopifyPixelHit so `shopify-start` can fill the
order number when the button URL only carries the amount. Phone/email
still come from the buyer form: no pixel on Basic can read PII.

CSRF is exempt (cross-origin browser POST). CORS headers come from
securepay.cors.SimpleCORSMiddleware; the path is listed in
CORS_PUBLIC_ALLOW_ALL_PATH_PREFIXES so real devices can reach it.
"""
import ipaddress
import json

from django.http import HttpResponseBadRequest, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from payments.api.v1.checkout_sessions import _client_ip
from payments.models import ShopifyPixelHit


def _clean_ip(request):
    raw = _client_ip(request)
    try:
        ipaddress.ip_address(str(raw))
    except ValueError:
        return None
    return str(raw)


def _text(value, limit=255):
    return str(value or "").strip()[:limit]


@method_decorator(csrf_exempt, name="dispatch")
class ShopifyPixelCollectView(View):
    """Store one pixel hit, log it to the server console, ack it."""

    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        if not isinstance(payload, dict):
            return HttpResponseBadRequest("invalid json")

        hit = ShopifyPixelHit.objects.create(
            order_id=_text(payload.get("order_id"), 64),
            order_name=_text(payload.get("order_name"), 64),
            amount=_text(payload.get("amount"), 32),
            currency=_text(payload.get("currency"), 10).upper(),
            customer_ip=_clean_ip(request),
            customer_user_agent=request.headers.get("User-Agent", "")[:255],
        )
        print("[shopify-pixel]", json.dumps({
            "order_id": hit.order_id,
            "order_name": hit.order_name,
            "amount": hit.amount,
            "currency": hit.currency,
            "ip": str(hit.customer_ip or ""),
        }))

        return JsonResponse({"ok": True})
