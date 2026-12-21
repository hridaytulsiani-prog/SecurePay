"""StoreHippo order webhook receiver (NEW, additive only).

POST /payments/v1/storehippo-order-webhook/ with the raw order JSON
from Advanced Settings > Webhooks (Order Create / Order Update events).

Unlike the external-gateway redirect (runs in the buyer browser and may
carry amount alone), this server-to-server POST carries the full order
record. Each delivery is stored raw as a StoreHippoOrderEvent and the
key fields are printed to the server console, so the first live
delivery reveals StoreHippo's exact field names.

Authentication is the shared secret entered in the webhook settings.
Set it as STOREHIPPO_ORDER_WEBHOOK_SECRET. When set, a delivery must
carry it either as `?secret=` or in the X-StoreHippo-Signature header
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
from payments.models import StoreHippoOrderEvent


def _as_dict(value):
    return value if isinstance(value, dict) else {}


def _first(payload, *names):
    """Return the first non-empty value across StoreHippo's key spellings."""
    for name in names:
        value = payload.get(name)
        if isinstance(value, (dict, list)):
            continue
        text = str(value or "").strip()
        if text:
            return text
    return ""


@method_decorator(csrf_exempt, name="dispatch")
class StoreHippoOrderWebhookView(View):
    """Store one order delivery, log its customer fields, ack it."""

    def post(self, request, *args, **kwargs):
        raw = request.body
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return HttpResponseBadRequest("invalid json")

        if not isinstance(payload, dict):
            return HttpResponseBadRequest("invalid json")

        secret = str(getattr(settings, "STOREHIPPO_ORDER_WEBHOOK_SECRET", "") or "")
        if secret:
            query_secret = str(request.GET.get("secret") or "")
            sent = request.headers.get("X-StoreHippo-Signature", "")
            good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
            if not query_secret and not sent:
                return JsonResponse({"ok": False, "error": "missing signature"}, status=401)
            if query_secret and not hmac.compare_digest(query_secret, secret):
                return JsonResponse({"ok": False, "error": "bad signature"}, status=401)
            if sent and not hmac.compare_digest(sent, good):
                return JsonResponse({"ok": False, "error": "bad signature"}, status=401)
        else:
            print("[storehippo-order] WARNING: no STOREHIPPO_ORDER_WEBHOOK_SECRET set; accepting unsigned delivery")

        topic = (
            request.headers.get("X-StoreHippo-Topic", "")
            or _first(payload, "event", "topic", "webhook_event")
        )[:64]
        store = (
            request.headers.get("X-StoreHippo-Store", "")
            or _first(payload, "store", "store_name")
        )[:128]
        event = StoreHippoOrderEvent.objects.create(
            topic=topic, store=store, payload=payload, customer_ip=_clean_ip(request),
        )

        customer = _as_dict(payload.get("customer")) or _as_dict(payload.get("user"))
        shipping = _as_dict(payload.get("shipping_address")) or _as_dict(payload.get("shipping"))
        billing = _as_dict(payload.get("billing_address")) or _as_dict(payload.get("billing"))
        address = shipping or billing
        email = _first(payload, "email", "customer_email") or _first(customer, "email", "e_mail")
        phone = (
            _first(payload, "phone", "mobile", "customer_phone", "phone_number")
            or _first(customer, "phone", "mobile")
            or _first(address, "phone", "mobile")
        )
        print("[storehippo-order]", json.dumps({
            "id": event.id,
            "order": _first(payload, "order_id", "orderId", "order_number", "orderNumber", "txn_id", "id"),
            "email": email,
            "phone": phone,
            "name": (_first(customer, "first_name", "firstname", "name") + " " + _first(customer, "last_name", "lastname")).strip(),
            "city": _first(address, "city"),
            "pincode": _first(payload, "pincode", "pin_code", "zip", "postcode") or _first(address, "zip", "postcode", "pincode", "pin_code"),
            "total": _first(payload, "total", "grand_total", "amount", "order_amount", "price"),
        }))

        return JsonResponse({"ok": True, "event_id": event.id})
