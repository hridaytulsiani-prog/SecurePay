"""Tell Shopify Flow that a Shopify order has been paid.

After a successful payment, POST {"orderNumber": "#1001"} to the Workflow
Webhooks URL of the store. The Flow behind that URL marks the order as paid.

Configured for one store: only sessions of SHOPIFY_FLOW_MERCHANT_KEY are
sent, so another merchant's order number can never mark this store's order.
"""
import logging
import threading
import time

import requests
from django.conf import settings

from payments.services.shopify_app_paid import notify_app_order_paid


logger = logging.getLogger(__name__)

RETRY_DELAYS_SECONDS = (0, 2, 10)


def _order_name(value):
    """Return the Shopify order name; a typed '1001' becomes '#1001'."""
    text = str(value or "").strip()
    return f"#{text}" if text.isdigit() and len(text) < 10 else text


def _send(url, token, order_name):
    for delay in RETRY_DELAYS_SECONDS:
        time.sleep(delay)
        try:
            response = requests.post(
                url,
                json={"orderNumber": order_name},
                headers={"X-Api-Key": token},
                timeout=10,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            # The exception text holds the webhook URL, so log only its type.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            logger.warning("[shopify-flow] order %s: %s (HTTP %s)", order_name, type(exc).__name__, status)
            continue
        logger.warning("[shopify-flow] order %s: sent", order_name)
        return
    logger.error("[shopify-flow] order %s: NOT sent, mark it as paid in Shopify by hand", order_name)


def notify_order_paid(session):
    """Send the paid order to Shopify Flow without delaying the payment reply."""
    if session is None or (session.page_snapshot or {}).get("title") != "shopify":
        return
    if notify_app_order_paid(session):
        return
    url = getattr(settings, "SHOPIFY_FLOW_WEBHOOK_URL", "")
    token = getattr(settings, "SHOPIFY_FLOW_WEBHOOK_TOKEN", "")
    merchant_key = getattr(settings, "SHOPIFY_FLOW_MERCHANT_KEY", "")
    if not (url and token and merchant_key):
        logger.warning("[shopify-flow] not configured; order not sent")
        return
    if session.merchant_key != merchant_key:
        return
    order_name = _order_name((session.order_snapshot or {}).get("order_id"))
    if not order_name:
        return
    threading.Thread(target=_send, args=(url, token, order_name), daemon=True).start()
