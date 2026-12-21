from django.http import JsonResponse
from django.views import View

from payments.models import MerchantInfo


# Default brand kit: what every store shows until the merchant edits it
# in the dashboard. Kept in code (not in the DB) so a blank field always
# means "use the default", never an empty button.
DEFAULT_BUTTON_TEXT = "Pay with EscroSafe"
DEFAULT_BUTTON_SUBTEXT = "Secure UPI payment, held until delivery"
DEFAULT_BUTTON_COLOR = "#eef1f0"
DEFAULT_BUTTON_TEXT_COLOR = "#173d38"
DEFAULT_BUTTON_SUBTEXT_COLOR = "#5b6f6a"
DEFAULT_BUTTON_WIDTH = "full"
DEFAULT_BUTTON_LOGO = "long"


class ButtonConfigView(View):
    """Public config consumed by the one-line SecurePay button SDK."""

    def get(self, request, *args, **kwargs):
        merchant_key = str(request.GET.get("merchant_key") or request.GET.get("merchantKey") or "").strip()
        if not merchant_key:
            return JsonResponse({"ok": False, "error": "merchant_key is required"}, status=400)

        merchant = MerchantInfo.objects.filter(merchant_key=merchant_key).first()
        if not merchant:
            return JsonResponse({"ok": False, "error": "invalid merchant_key"}, status=404)

        return JsonResponse({
            "ok": True,
            "button_text": (merchant.button_text or "").strip() or DEFAULT_BUTTON_TEXT,
            "button_subtext": (merchant.button_subtext or "").strip() or DEFAULT_BUTTON_SUBTEXT,
            "button_color": (merchant.button_color or "").strip() or DEFAULT_BUTTON_COLOR,
            "button_icon_url": (merchant.button_icon_url or "").strip(),
            "button_text_color": (merchant.button_text_color or "").strip() or DEFAULT_BUTTON_TEXT_COLOR,
            "button_subtext_color": (merchant.button_subtext_color or "").strip() or DEFAULT_BUTTON_SUBTEXT_COLOR,
            "button_width": (merchant.button_width or "").strip() or DEFAULT_BUTTON_WIDTH,
            "button_logo": (merchant.button_logo or "").strip() or DEFAULT_BUTTON_LOGO,
            "checkout_field_mapping": merchant.checkout_field_mapping or {},
        })
