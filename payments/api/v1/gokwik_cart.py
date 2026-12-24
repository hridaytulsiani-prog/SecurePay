"""Trial receiver for GoKwik's abandoned cart webhook.

POST /payments/v1/gokwik-cart-webhook/  with header ``X-API-KEY: <GOKWIK_CART_WEBHOOK_SECRET>``

It only answers two questions: which fields GoKwik sends, and how long after the
buyer leaves. Nothing is stored, and the log holds field names and value types,
never the buyer's details. With no secret configured every call is refused.
"""
import hmac
import json
import logging

from django.conf import settings
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

logger = logging.getLogger(__name__)


def shape(value):
    """The payload with every value replaced by its type name."""
    if isinstance(value, dict):
        return {key: shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    if value in (None, ""):
        return "empty"
    return type(value).__name__


@method_decorator(csrf_exempt, name="dispatch")
class GoKwikCartWebhookView(View):
    def post(self, request, *args, **kwargs):
        secret = str(getattr(settings, "GOKWIK_CART_WEBHOOK_SECRET", "") or "")
        sent = request.headers.get("X-API-KEY", "")
        if not secret or not hmac.compare_digest(sent.encode(), secret.encode()):
            return JsonResponse({"ok": False}, status=401)
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return JsonResponse({"ok": False}, status=400)
        # WARNING level so it reaches the server log without extra logging setup.
        logger.warning("GoKwik cart webhook fields: %s", json.dumps(shape(body)))
        return JsonResponse({"ok": True})
