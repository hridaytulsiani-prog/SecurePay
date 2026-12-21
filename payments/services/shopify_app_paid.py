"""Tell the EscroSafe Shopify app that a connected store's order has been paid.

The app then removes the COD charge and discount from the order and marks it
paid. The app's address arrives with each order it forwards (``_app_url``).

A GoKwik COD order cannot be marked paid, so the app replaces it with a new paid
order; the old one is then marked Cancelled in GoKwik as well.
"""
import logging
import threading
import time

import requests
from django.conf import settings

from payments.models import ShopifyOrderEvent, ShopifyStore

logger = logging.getLogger(__name__)

RETRY_DELAYS_SECONDS = (0, 2, 10)
GOKWIK_UPDATE_URL = "https://gkx.gokwik.co/v3/orders/update"


def _find_order(session):
    """Return (shop, payload) for a paid session of an app-connected store, else None."""
    name = str((session.order_snapshot or {}).get("order_id") or "").strip().lstrip("#")
    if not name:
        return None
    shops = ShopifyStore.objects.filter(
        merchant__merchant_key=session.merchant_key, is_active=True, installed_at__isnull=False,
    ).values_list("shop_domain", flat=True)
    for event in ShopifyOrderEvent.objects.filter(shop_domain__in=list(shops)).order_by("-created_at")[:200]:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if str(payload.get("name") or "").lstrip("#") == name and payload.get("_app_url"):
            return event.shop_domain, payload
    return None


def _cancel_in_gokwik(shop, order_id):
    """Mark the replaced COD order Cancelled in the store's GoKwik record.

    One store's keys for the pilot: ``GOKWIK_SHOP`` names the store they belong to.
    """
    app_id = str(getattr(settings, "GOKWIK_APP_ID", "") or "")
    app_secret = str(getattr(settings, "GOKWIK_APP_SECRET", "") or "")
    if not app_id or not app_secret or shop != getattr(settings, "GOKWIK_SHOP", ""):
        logger.error("[gokwik] order %s: no keys for %s, cancel it in GoKwik by hand", order_id, shop)
        return
    try:
        response = requests.post(
            GOKWIK_UPDATE_URL,
            json={"merchant_order_id": str(order_id), "order_status": "Cancelled"},
            headers={"gk-app-id": app_id, "gk-app-secret": app_secret},
            timeout=30,
        )
        response.raise_for_status()
        if not response.json().get("success"):
            raise ValueError("refused")
    except (requests.RequestException, ValueError) as exc:
        logger.error("[gokwik] order %s: NOT cancelled (%s), do it by hand", order_id, type(exc).__name__)
        return
    logger.warning("[gokwik] order %s: marked Cancelled", order_id)


def _send(url, secret, body, gokwik=False):
    for delay in RETRY_DELAYS_SECONDS:
        time.sleep(delay)
        try:
            response = requests.post(url, json=body, headers={"Authorization": f"Bearer {secret}"}, timeout=30)
            response.raise_for_status()
        except requests.RequestException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning("[shopify-app-paid] order %s: %s (HTTP %s)", body["order_id"], type(exc).__name__, status)
            continue
        logger.warning("[shopify-app-paid] order %s: marked paid", body["order_id"])
        if gokwik:
            _cancel_in_gokwik(body["shop"], body["order_id"])
        return
    logger.error("[shopify-app-paid] order %s: NOT marked, check it in Shopify", body["order_id"])


def notify_app_order_paid(session):
    """True when this order belongs to the app (so Shopify Flow is not used)."""
    try:
        found = _find_order(session)
    except Exception:
        # Never let this lookup break the payment reply.
        logger.exception("[shopify-app-paid] could not look up the order")
        return False
    if found is None:
        return False
    shop, payload = found
    secret = str(getattr(settings, "SHOPIFY_APP_SHARED_SECRET", "") or "")
    if secret:
        body = {"shop": shop, "order_id": payload.get("id"), "amount": str((session.order_snapshot or {}).get("amount") or "")}
        url = str(payload["_app_url"]).rstrip("/") + "/api/paid"
        gateways = payload.get("payment_gateway_names") or []
        gokwik = any("gokwik" in str(name).lower() for name in gateways)
        # The app has no product access, so it gets the variant ids from here.
        variants = {
            str(line["id"]): line["variant_id"]
            for line in payload.get("line_items") or []
            if line.get("id") and line.get("variant_id")
        }
        if gokwik and variants:
            body["variants"] = variants
        threading.Thread(target=_send, args=(url, secret, body, gokwik), daemon=True).start()
    return True
