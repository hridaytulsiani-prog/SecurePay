"""Server-to-server API used by the EscroSafe Shopify app.

POST /payments/v1/shopify-app/order/  {shop, order} -> a new order (orders/create)
GET  /payments/v1/shopify-app/pay/?shop=...&order=<id>  -> buyer's "Pay" button (public)
GET  /payments/v1/shopify-app/store/?shop=my-store.myshopify.com  -> current settings
POST /payments/v1/shopify-app/store/  {shop, merchant_key, discount_percent} -> connect or update

Only the app's server calls this, never a browser. It proves itself with
``Authorization: Bearer <SHOPIFY_APP_SHARED_SECRET>``; the app has already
verified which shop is asking. With no secret configured every call is refused.
"""
import hmac
import json
import re
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils.html import escape
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.http import urlencode
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from payments.api.v1.shopify_order import record_order
from payments.api.v1.shopify_start import order_pay_kind
from payments.models import MerchantInfo, ShopifyOrderEvent, ShopifyStore
from payments.services.shopify_pricing import prepaid_amount

SHOP_DOMAIN = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")


# How many 3-second reloads the pay page waits for an order that has not arrived (about one minute).
WAIT_ATTEMPTS = 20


def _error(message, status=400, field=None):
    return JsonResponse({"ok": False, "error": message, "field": field}, status=status)


def _authorised(request):
    secret = str(getattr(settings, "SHOPIFY_APP_SHARED_SECRET", "") or "")
    sent = request.headers.get("Authorization", "")
    return bool(secret) and hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode())


def _store_data(store):
    if store is None:
        return {"ok": True, "connected": False}
    discount = store.prepaid_discount_percent
    return {
        "ok": True,
        "connected": store.is_active,
        "merchant_key": store.merchant.merchant_key,
        "merchant_name": store.merchant.merchant_name,
        "discount_percent": f"{discount:.2f}" if discount else "",
    }


@method_decorator(csrf_exempt, name="dispatch")
class ShopifyAppStoreView(View):
    def get(self, request, *args, **kwargs):
        if not _authorised(request):
            return _error("unauthorised", 401)
        shop = str(request.GET.get("shop") or "").strip().lower()
        if not SHOP_DOMAIN.match(shop):
            return _error("invalid shop", field="shop")
        store = ShopifyStore.objects.select_related("merchant").filter(shop_domain=shop).first()
        return JsonResponse(_store_data(store))

    def post(self, request, *args, **kwargs):
        if not _authorised(request):
            return _error("unauthorised", 401)
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return _error("invalid json")
        if not isinstance(body, dict):
            return _error("invalid json")

        shop = str(body.get("shop") or "").strip().lower()
        if not SHOP_DOMAIN.match(shop):
            return _error("invalid shop", field="shop")

        try:
            discount = Decimal(str(body.get("discount_percent") or "0").strip())
            if not discount.is_finite() or not 0 <= discount < 100:
                raise InvalidOperation
            discount = discount.quantize(Decimal("0.01"))
            if discount >= 100:
                raise InvalidOperation
        except InvalidOperation:
            return _error("Enter a number from 0 to 99.99", field="discount")

        merchant_key = str(body.get("merchant_key") or "").strip()
        merchant = MerchantInfo.objects.filter(merchant_key=merchant_key).first() if merchant_key else None
        if merchant is None:
            return _error("No EscroSafe merchant has this key", field="merchantKey")

        store, _ = ShopifyStore.objects.update_or_create(
            shop_domain=shop,
            defaults={
                "merchant": merchant,
                "prepaid_discount_percent": discount,
                "is_active": True,
                "uninstalled_at": None,
            },
        )
        if store.installed_at is None:
            store.installed_at = timezone.now()
            store.save(update_fields=["installed_at"])
        return JsonResponse(_store_data(store))


@method_decorator(csrf_exempt, name="dispatch")
class ShopifyAppOrderView(View):
    def post(self, request, *args, **kwargs):
        if not _authorised(request):
            return _error("unauthorised", 401)
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return _error("invalid json")
        order = body.get("order") if isinstance(body, dict) else None
        shop = str(body.get("shop") or "").strip().lower() if isinstance(body, dict) else ""
        if not isinstance(order, dict) or not SHOP_DOMAIN.match(shop):
            return _error("invalid order")
        if not ShopifyStore.objects.filter(shop_domain=shop, is_active=True).exists():
            # Not set up yet: keep no buyer details.
            return JsonResponse({"ok": True, "stored": False})
        app_url = str(body.get("app_url") or "")
        order = {**order, "_app_url": app_url if app_url.startswith("https://") else ""}
        record_order(request, "orders/create", shop, order)
        return JsonResponse({"ok": True, "stored": True})


def _page(message, status, reload_url=None):
    refresh = f"<meta http-equiv='refresh' content='3;url={escape(reload_url)}'>" if reload_url else ""
    return HttpResponse(
        f"<html><head><meta name='viewport' content='width=device-width'>{refresh}</head>"
        f"<body style='font-family:sans-serif;padding:32px'><h3>{message}</h3></body></html>",
        status=status,
    )


class ShopifyAppPayView(View):
    """The thank-you button. The amount is worked out here, never taken from the link."""

    def get(self, request, *args, **kwargs):
        shop = str(request.GET.get("shop") or "").strip().lower()
        order_id = str(request.GET.get("order") or "").rsplit("/", 1)[-1]
        store = ShopifyStore.objects.select_related("merchant").filter(shop_domain=shop, is_active=True).first()
        if store is None or not re.fullmatch(r"[0-9]{1,19}", order_id):
            return _page("This payment link is not valid.", 404)
        event = ShopifyOrderEvent.objects.filter(shop_domain=shop, payload__id=int(order_id)).order_by("-created_at").first()
        if event is None:
            # The order can arrive a few seconds after the buyer sees the button. Wait a little, then say so
            # instead of reloading forever (it means the order never reached us).
            attempt = int(request.GET.get("n") or 0) if str(request.GET.get("n") or "0").isdigit() else 0
            if attempt >= WAIT_ATTEMPTS:
                return _page(
                    "We could not find your order yet. Please close this page and tap the pay button again in a minute.",
                    404,
                )
            query = request.GET.copy()
            query["n"] = str(attempt + 1)
            return _page("Getting your order ready...", 202, reload_url=f"{request.path}?{query.urlencode()}")
        payload = event.payload
        amount = prepaid_amount(payload) if order_pay_kind(payload) else None
        if amount is None:
            return _page("This order cannot be paid with EscroSafe.", 409)
        query = {
            "merchant_key": store.merchant.merchant_key,
            "order_id": str(payload.get("name") or ""),
            "amount": str(amount),
            "currency": str(payload.get("currency") or "INR"),
        }
        return HttpResponseRedirect(f"{reverse('shopify-start')}?{urlencode(query)}")


WATCH_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>How EscroSafe works</title>
<style>
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:18px;padding:20px;
background:#0b1220;color:#fff;font-family:Montserrat,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
img{height:34px;width:auto}h1{margin:0;font-size:18px;font-weight:700;text-align:center}
video{width:100%;max-width:960px;max-height:72vh;border-radius:14px;background:#000;box-shadow:0 18px 50px rgba(0,0,0,.5)}
p{margin:0;font-size:13px;color:#9fb0c8}
</style></head><body>
<img src="https://merchant.escrosafe.com/escrosafe-logo.png" alt="EscroSafe">
<h1>How EscroSafe works</h1>
<video id="v" src="https://merchant.escrosafe.com/escrosafe-video.mp4" controls playsinline preload="auto" autoplay></video>
<p id="note" hidden>Tap play to watch with sound.</p>
<script>
var v=document.getElementById('v');
v.play().catch(function(){v.muted=true;v.play().then(function(){document.getElementById('note').hidden=false}).catch(function(){})});
</script></body></html>"""


class ShopifyAppWatchView(View):
    """The 'Watch how EscroSafe works' link: a plain video page, no login, served by the backend."""

    def get(self, request, *args, **kwargs):
        return HttpResponse(WATCH_PAGE, content_type="text/html; charset=utf-8")
