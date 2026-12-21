"""Wix order webhook receiver (NEW, additive only).

POST /payments/v1/wix-order-webhook/ with the raw order JSON from the
Wix site (order-created event forwarded by Velo backend code).

Unlike the thank-you button (runs in the buyer browser and may carry
order id and amount alone), this server-to-server POST carries the full
order record. Each delivery is stored raw as a WixOrderEvent and the key
fields are printed to the server console, so the first live delivery
reveals Wix's exact field names.

Authentication is the shared secret entered in the Velo forwarding
code. Set it as WIX_ORDER_WEBHOOK_SECRET. When set, a delivery must
carry it either as `?secret=` or in the X-Wix-Signature header
(HMAC-SHA256 hex over the raw body). Local dev with no secret
configured accepts and logs a warning.
"""
import hashlib
import hmac
import json

from django.conf import settings
from django.http import HttpResponseBadRequest, JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from payments.api.v1.shopify_pixel import _clean_ip
from payments.models import WixOrderEvent


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _first(payload, *names):
    """Return the first non-empty value across Wix's key spellings."""
    for name in names:
        value = payload.get(name)
        if isinstance(value, (dict, list)):
            continue
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _buyer_details(payload):
    """Buyer contact block: Wix nests it under buyerInfo/contactDetails."""
    buyer = _as_dict(payload.get("buyerInfo"))
    contact = _as_dict(buyer.get("contactDetails"))
    if not contact:
        contact = _as_dict(payload.get("contactDetails"))
    return buyer, contact


@method_decorator(csrf_exempt, name="dispatch")
class WixOrderWebhookView(View):
    """Store one order delivery, log its customer fields, ack it."""

    def post(self, request, *args, **kwargs):
        raw = request.body
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        if not isinstance(payload, dict):
            return HttpResponseBadRequest("invalid json")

        secret = str(getattr(settings, "WIX_ORDER_WEBHOOK_SECRET", "") or "")
        if secret:
            query_secret = str(request.GET.get("secret") or "")
            sent = request.headers.get("X-Wix-Signature", "")
            good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
            if not query_secret and not sent:
                return JsonResponse({"ok": False, "error": "missing signature"}, status=401)
            if query_secret and not hmac.compare_digest(query_secret, secret):
                return JsonResponse({"ok": False, "error": "bad signature"}, status=401)
            if sent and not hmac.compare_digest(sent, good):
                return JsonResponse({"ok": False, "error": "bad signature"}, status=401)
        else:
            print("[wix-order] WARNING: no WIX_ORDER_WEBHOOK_SECRET set; accepting unsigned delivery")

        topic = (
            request.headers.get("X-Wix-Topic", "")
            or _first(payload, "event", "topic", "webhook_event")
        )[:64]
        site = (
            request.headers.get("X-Wix-Site", "")
            or _first(payload, "site", "site_name")
        )[:128]
        event = WixOrderEvent.objects.create(
            topic=topic, site=site, payload=payload, customer_ip=_clean_ip(request),
        )

        buyer, contact = _buyer_details(payload)
        shipping = (
            _as_dict(payload.get("shippingInfo"))
            or _as_dict(payload.get("shipping_address"))
            or _as_dict(payload.get("shipping"))
        )
        billing = _as_dict(payload.get("billingInfo")) or _as_dict(payload.get("billing_address"))
        address = shipping or billing
        email = (
            _first(payload, "email", "buyer_email")
            or _first(buyer, "email")
            or _first(contact, "email")
        )
        phone = (
            _first(payload, "phone", "mobile", "buyer_phone")
            or _first(buyer, "phone")
            or _first(contact, "phone")
            or _first(address, "phone")
        )
        totals = _as_dict(payload.get("priceSummary")) or _as_dict(payload.get("totals"))
        print("[wix-order]", json.dumps({
            "id": event.id,
            "order": _first(payload, "orderId", "order_id", "orderNumber", "order_number", "number", "code", "id"),
            "email": email,
            "phone": phone,
            "name": (
                _first(contact, "firstName", "first_name")
                + " "
                + _first(contact, "lastName", "last_name")
            ).strip() or _first(buyer, "name"),
            "city": _first(address, "city"),
            "pincode": _first(address, "zip", "zipCode", "zip_code", "postcode", "pincode", "pin_code"),
            "total": _first(payload, "total", "grand_total", "amount", "price") or _first(totals, "total", "grandTotal"),
        }))

        return JsonResponse({"ok": True, "event_id": event.id})
