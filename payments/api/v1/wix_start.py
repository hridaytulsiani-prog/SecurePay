"""Wix one-click start (NEW, additive only).

GET /payments/v1/wix-start/?merchant_key=...&order_id=...&amount=...&...

Creates a checkout session from URL query params (the Velo thank-you
page button fills them in) and 302-redirects straight to the QR/payment
page (/checkout?session_id=...).

Nothing in the existing POST /payments/v1/checkout-sessions/ flow is
touched; this view only *imports* its helpers and the session models.
"""
import re
from decimal import Decimal, InvalidOperation

from django.http import HttpResponse
from django.views import View
from django.utils.html import escape

from payments.api.v1.checkout_sessions import (
    TEST_MODE_KEY,
    TEST_STATUS_KEY,
    _checkout_url,
    _client_ip,
    _ensure_merchant_order,
    _expire_stale_session,
    _is_pending_session_valid,
    _is_test_session,
    _validate_test_order,
)
from payments.auth import merchant_order_restriction
from payments.models import CheckoutSession, MerchantInfo, WixOrderEvent


def _first(query, *names):
    """Return the first non-empty query value across alias names."""
    for name in names:
        value = str(query.get(name) or "").strip()
        if value:
            return value
    return ""


def _clean_amount(value):
    """Accept formatted totals like '2,000.00' or 'Rs. 199.00'."""
    text = str(value or "").replace(",", "").strip()
    if not text or "{{" in text or "}}" in text:
        return ""
    kept = "".join(ch for ch in text if ch.isdigit() or ch == ".")
    if kept.count(".") > 1:
        first, _, rest = kept.partition(".")
        kept = first + "." + rest.replace(".", "")
    return kept.strip(".")


def _payload_total_and_shipping(payload):
    """Return (total, shipping) from a stored payload, else (None, 0)."""
    totals = payload.get("priceSummary") if isinstance(payload.get("priceSummary"), dict) else {}
    if not totals:
        totals = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
    try:
        total = Decimal(_clean_amount(
            payload.get("total")
            or payload.get("grand_total")
            or payload.get("amount")
            or totals.get("total")
            or ""
        ))
    except (InvalidOperation, ValueError):
        return None, Decimal("0")
    shipping = Decimal("0")
    candidates = [
        payload.get("shipping"),
        payload.get("shippingPrice"),
        payload.get("shipping_price"),
        (payload.get("shippingInfo") or {}).get("cost") if isinstance(payload.get("shippingInfo"), dict) else "",
    ]
    for candidate in candidates:
        if isinstance(candidate, (dict, list)):
            continue
        try:
            shipping += Decimal(_clean_amount(candidate))
        except (InvalidOperation, ValueError):
            continue
    return total, shipping


def _find_event_by_order(order_id):
    """Return the stored webhook payload for one exact order number."""
    order_id = str(order_id or "").strip()
    if not order_id or "{{" in order_id:
        return None
    for event in WixOrderEvent.objects.order_by("-created_at")[:25]:
        payload = event.payload if isinstance(event.payload, dict) else {}
        names = {
            str(payload.get(key) or "").strip()
            for key in ("orderId", "order_id", "orderNumber", "order_number", "number", "code", "id")
        }
        if order_id in names:
            return payload
    return None


def _apply_event_customer(customer_snapshot, payload):
    """Fill empty name/phone/email/address fields from a stored payload."""
    if not isinstance(payload, dict):
        return
    buyer = payload.get("buyerInfo") if isinstance(payload.get("buyerInfo"), dict) else {}
    contact = buyer.get("contactDetails") if isinstance(buyer.get("contactDetails"), dict) else {}
    if not contact:
        contact = payload.get("contactDetails") if isinstance(payload.get("contactDetails"), dict) else {}
    customer = payload.get("customer") if isinstance(payload.get("customer"), dict) else {}
    shipping = payload.get("shippingInfo") if isinstance(payload.get("shippingInfo"), dict) else {}
    if not shipping:
        shipping = payload.get("shipping_address") if isinstance(payload.get("shipping_address"), dict) else {}
    name = (str(contact.get("firstName") or "") + " " + str(contact.get("lastName") or "")).strip()
    if not name:
        name = (
            str(contact.get("first_name") or "")
            + " "
            + str(contact.get("last_name") or "")
        ).strip()
    if not name:
        name = str(customer.get("name") or buyer.get("name") or payload.get("buyer_name") or "").strip()
    phone = (
        str(payload.get("phone") or "").strip()
        or str(contact.get("phone") or "").strip()
        or str(customer.get("phone") or "").strip()
        or str(shipping.get("phone") or "").strip()
    )
    email = (
        str(payload.get("email") or "").strip()
        or str(contact.get("email") or "").strip()
        or str(customer.get("email") or "").strip()
    )
    address = " ".join(
        str(shipping.get(key) or "").strip()
        for key in ("address", "address1", "address2", "city", "state", "zip", "zipCode", "postcode", "pincode", "country")
    )
    address = " ".join(address.split())
    if name and not customer_snapshot["name"]:
        customer_snapshot["name"] = name
    if phone and not customer_snapshot["phone"]:
        customer_snapshot["phone"] = phone
    if email and not customer_snapshot["email"]:
        customer_snapshot["email"] = email
    if address and not customer_snapshot["address"]:
        customer_snapshot["address"] = address


def _error_page(message, status):
    safe = str(message or "Something went wrong")
    html = (
        "<html><body style='font-family:sans-serif;padding:32px'>"
        "<h3>EscroSafe payment could not start</h3>"
        "<p>" + safe.replace("&", "&amp;").replace("<", "&lt;") + "</p>"
        "<p><a href='javascript:history.back()'>Go back to the shop</a></p>"
        "</body></html>"
    )
    return HttpResponse(html, status=status, content_type="text/html")


def _details_form(query, missing):
    """Fallback when Wix did not pass order data: buyer fills it."""
    def val(name):
        raw = str(query.get(name) or "")
        if "{{" in raw or "}}" in raw:
            raw = ""
        if name == "amount":
            raw = _clean_amount(raw)
        return escape(raw)

    fields = (
        ("order_id", "Wix order number", True),
        ("amount", "Amount (INR)", True),
        ("name", "Full name", False),
        ("phone", "Phone number", True),
        ("email", "Email", False),
        ("address", "Delivery address with 6-digit pincode", False),
    )
    inputs = ""
    for fname, label, required in fields:
        req = " required" if required else ""
        inputs += (
            f"<label style='display:block;margin:10px 0 2px'>{escape(label)}</label>"
            f"<input name='{fname}' value='{val(fname)}'{req} "
            f"style='width:100%;padding:10px;border:1px solid #ccc;border-radius:8px'/>"
        )
    hidden = "".join(
        f"<input type='hidden' name='{escape(k)}' value='{val(k)}'/>"
        for k in ("merchant_key", "test_mode", "currency", "checkout_base_url", "source_url", "source_origin", "waive_fee")
    )
    return HttpResponse(
        "<html><body style='font-family:sans-serif;padding:24px;max-width:480px;margin:auto'>"
        "<h3>Complete your EscroSafe payment</h3>"
        f"<p>Still needed: <b>{escape(', '.join(missing))}</b>.</p>"
        f"<form method='get'>{hidden}{inputs}"
        "<button type='submit' style='margin-top:14px;padding:12px;width:100%;"
        "border:0;border-radius:8px;background:#173d38;color:#fff;font-size:16px'>"
        "Pay with EscroSafe</button></form></body></html>"
    )


def _phone_form(query):
    """Slim form: order and amount already known, only phone is missing."""
    hidden = "".join(
        f"<input type='hidden' name='{escape(k)}' value='{escape(v)}'/>"
        for k, v in query.items()
    )
    return HttpResponse(
        "<html><body style='font-family:sans-serif;padding:24px;max-width:480px;margin:auto'>"
        "<h3>Complete your EscroSafe payment</h3>"
        "<p>Order and amount are set. Enter your phone number to get the QR.</p>"
        f"<form method='get'>{hidden}"
        "<label style='display:block;margin:10px 0 2px'>Phone number</label>"
        "<input name='phone' required "
        "style='width:100%;padding:10px;border:1px solid #ccc;border-radius:8px'/>"
        "<button type='submit' style='margin-top:14px;padding:12px;width:100%;"
        "border:0;border-radius:8px;background:#173d38;color:#fff;font-size:16px'>"
        "Pay with EscroSafe</button></form></body></html>"
    )


class WixStartView(View):
    """GET-only bridge: query params in, 302 to ?session_id=... out."""

    def get(self, request, *args, **kwargs):
        query = request.GET
        merchant_key = str(query.get("merchant_key") or "").strip()
        if not merchant_key:
            return _error_page("merchant_key is required", status=400)

        merchant = MerchantInfo.objects.filter(merchant_key=merchant_key).first()
        if not merchant:
            return _error_page("invalid merchant_key", status=401)

        test_mode = str(query.get("test_mode") or "").lower() == "true"
        if not test_mode:
            restriction = merchant_order_restriction(merchant)
            if restriction:
                return _error_page(
                    restriction.get("error") if isinstance(restriction, dict) else "order not allowed",
                    status=403,
                )

        address = _first(query, "address", "shipping_address", "customer_address")
        pincode = _first(query, "pincode", "pin_code", "zip", "zipCode", "postcode")
        if pincode and pincode not in address:
            address = (address + " " + pincode).strip()

        customer_snapshot = {
            "name": _first(query, "name", "customer_name", "fullname", "firstName"),
            "phone": _first(query, "phone", "mobile", "customer_phone", "phone_number"),
            "email": _first(query, "email", "customer_email", "e_mail"),
            "address": address,
            "pincode": pincode,
            "city": _first(query, "city"),
            "state": _first(query, "state"),
            "country": _first(query, "country"),
        }
        order_snapshot = {
            "order_id": _first(query, "order_id", "orderId", "order_number", "orderNumber", "oid", "number"),
            "amount": _clean_amount(_first(query, "amount", "total", "grand_total", "order_amount", "price")),
            "currency": (_first(query, "currency") or "INR")[:10].upper(),
        }
        page_snapshot = {"title": "wix", "url": "", "origin": ""}
        source_origin = str(query.get("source_origin") or "")[:255]
        source_url = str(query.get("source_url") or request.META.get("HTTP_REFERER") or "")
        order_id = order_snapshot["order_id"]
        payload = _find_event_by_order(order_id) if order_id else None
        if payload is not None:
            _apply_event_customer(customer_snapshot, payload)
            if str(query.get("waive_fee") or "").lower() == "true":
                total, shipping = _payload_total_and_shipping(payload)
                if total is not None and shipping > 0:
                    prepaid = total - shipping
                    if prepaid > 0:
                        order_snapshot["amount"] = str(prepaid)

        missing = []
        if not order_snapshot["order_id"]:
            missing.append("order number")
        if not order_snapshot["amount"]:
            missing.append("amount")
        if not customer_snapshot["phone"]:
            missing.append("phone")
        if not test_mode and not re.search(r"\b\d{6}\b", customer_snapshot["address"] or ""):
            missing.append("delivery address with pincode")
        if missing == ["phone"]:
            phone_query = query.copy()
            phone_query["order_id"] = order_snapshot["order_id"]
            return _phone_form(phone_query)
        if missing:
            form_query = query.copy()
            form_query["order_id"] = order_snapshot["order_id"]
            return _details_form(form_query, missing)

        try:
            if test_mode:
                _validate_test_order(customer_snapshot, order_snapshot)
                order_snapshot[TEST_MODE_KEY] = True
                order_snapshot[TEST_STATUS_KEY] = "NOT_STARTED"
            else:
                _ensure_merchant_order(merchant, customer_snapshot, order_snapshot)
        except ValueError as error:
            return _error_page(str(error), status=400)

        existing_session = None
        if order_id:
            candidates = CheckoutSession.objects.filter(
                merchant=merchant,
                status=CheckoutSession.STATUS_CREATED,
                source_url=source_url,
                order_snapshot__order_id=order_id,
            )
            existing_session = next(
                (
                    candidate
                    for candidate in candidates.order_by("-created_at")[:10]
                    if _is_test_session(candidate) == test_mode
                ),
                None,
            )

        if _is_pending_session_valid(existing_session):
            session = existing_session
            session.customer_snapshot = customer_snapshot
            session.order_snapshot = order_snapshot
            session.page_snapshot = page_snapshot
            session.source_origin = source_origin
            session.source_url = source_url
            session.customer_user_agent = request.headers.get("User-Agent", "")
            session.customer_ip = _client_ip(request)
            session.save(update_fields=[
                "customer_snapshot",
                "order_snapshot",
                "page_snapshot",
                "source_origin",
                "source_url",
                "customer_user_agent",
                "customer_ip",
                "updated_at",
            ])
        else:
            _expire_stale_session(existing_session)
            session = CheckoutSession.objects.create(
                merchant=merchant,
                merchant_key=merchant_key,
                customer_snapshot=customer_snapshot,
                order_snapshot=order_snapshot,
                page_snapshot=page_snapshot,
                source_origin=source_origin,
                source_url=source_url,
                customer_user_agent=request.headers.get("User-Agent", ""),
                customer_ip=_client_ip(request),
            )

        checkout_base_url = str(query.get("checkout_base_url") or "").strip() or None
        target = _checkout_url(session.session_id, checkout_base_url)
        response = HttpResponse(status=302)
        response["Location"] = target
        return response
