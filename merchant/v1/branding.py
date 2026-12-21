# merchant/v1/branding.py
# Pay-button brand kit: default EscroSafe look for every store, editable
# per merchant from the dashboard Settings page. Blank means "use the
# default" — the public button-config never serves an empty value.
import re

from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from payments.api.v1.button_config import (
    DEFAULT_BUTTON_COLOR,
    DEFAULT_BUTTON_SUBTEXT,
    DEFAULT_BUTTON_TEXT,
    DEFAULT_BUTTON_TEXT_COLOR,
    DEFAULT_BUTTON_SUBTEXT_COLOR,
    DEFAULT_BUTTON_WIDTH,
    DEFAULT_BUTTON_LOGO,
)

BUTTON_WIDTHS = ("full", "compact")
BUTTON_LOGOS = ("long", "short", "none")
from payments.auth import get_merchant_from_session_token

MAX_TEXT_LENGTH = 40
MAX_SUBTEXT_LENGTH = 80
MAX_ICON_URL_LENGTH = 500
HEX_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _merchant(request):
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return get_merchant_from_session_token(token)


def _clean(value):
    return str(value or "").strip()


def _clean_color(value):
    text = _clean(value)
    if not text:
        return ""
    if not HEX_COLOR.match(text):
        raise ValueError("Button colour must be a hex code like #173d38.")
    return text.lower()


def _clean_icon_url(value):
    text = _clean(value)
    if not text:
        return ""
    if len(text) > MAX_ICON_URL_LENGTH or not text.lower().startswith("https://"):
        raise ValueError("Logo URL must be an https link.")
    return text


def _payload(merchant, with_defaults=False):
    text = _clean(merchant.button_text)
    subtext = _clean(merchant.button_subtext)
    color = _clean(merchant.button_color)
    icon = _clean(merchant.button_icon_url)
    text_color = _clean(merchant.button_text_color)
    subtext_color = _clean(merchant.button_subtext_color)
    width = _clean(merchant.button_width).lower()
    logo = _clean(merchant.button_logo).lower()
    width = width if width in BUTTON_WIDTHS else ""
    logo = logo if logo in BUTTON_LOGOS else ""
    if with_defaults:
        return {
            "button_text": text or DEFAULT_BUTTON_TEXT,
            "button_subtext": subtext or DEFAULT_BUTTON_SUBTEXT,
            "button_color": color or DEFAULT_BUTTON_COLOR,
            "button_icon_url": icon,
            "button_text_color": text_color or DEFAULT_BUTTON_TEXT_COLOR,
            "button_subtext_color": subtext_color or DEFAULT_BUTTON_SUBTEXT_COLOR,
            "button_width": width or DEFAULT_BUTTON_WIDTH,
            "button_logo": logo or DEFAULT_BUTTON_LOGO,
        }
    return {
        "button_text": text,
        "button_subtext": subtext,
        "button_color": color,
        "button_icon_url": icon,
        "button_text_color": text_color,
        "button_subtext_color": subtext_color,
        "button_width": width,
        "button_logo": logo,
    }


class MerchantBrandingView(APIView):
    def get(self, request):
        merchant = _merchant(request)
        if not merchant:
            return Response({"error": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)
        return Response(_payload(merchant))

    def post(self, request):
        merchant = _merchant(request)
        if not merchant:
            return Response({"error": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)
        data = request.data or {}
        try:
            text = _clean(data.get("button_text"))[:MAX_TEXT_LENGTH]
            subtext = _clean(data.get("button_subtext"))[:MAX_SUBTEXT_LENGTH]
            color = _clean_color(data.get("button_color"))
            icon = _clean_icon_url(data.get("button_icon_url"))
            text_color = _clean_color(data.get("button_text_color"))
            subtext_color = _clean_color(data.get("button_subtext_color"))
            width = _clean(data.get("button_width")).lower()
            logo = _clean(data.get("button_logo")).lower()
            if width and width not in BUTTON_WIDTHS:
                width_match = re.match(r"^(\d+)px$", width)
                if not width_match or not 200 <= int(width_match.group(1)) <= 800:
                    return Response({"error": "Button width must be full, compact, or 200px to 800px."}, status=status.HTTP_400_BAD_REQUEST)
            if logo and logo not in BUTTON_LOGOS:
                return Response({"error": "Button logo must be long, short or none."}, status=status.HTTP_400_BAD_REQUEST)
        except ValueError as error:
            return Response({"error": str(error)}, status=status.HTTP_400_BAD_REQUEST)
        merchant.button_text = text
        merchant.button_subtext = subtext
        merchant.button_color = color
        merchant.button_icon_url = icon
        merchant.button_text_color = text_color
        merchant.button_subtext_color = subtext_color
        merchant.button_width = width
        merchant.button_logo = logo
        merchant.save(update_fields=["button_text", "button_subtext", "button_color", "button_icon_url", "button_text_color", "button_subtext_color", "button_width", "button_logo"])
        return Response(_payload(merchant, with_defaults=True))
