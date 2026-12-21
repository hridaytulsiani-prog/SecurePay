"""Shopify one-click start (NEW, additive only).

GET /payments/v1/shopify-start/?merchant_key=...&order_id=...&amount=...&...

Creates a checkout session from URL query params (Shopify Liquid fills them
in) and 302-redirects straight to the QR/payment page
(/checkout?session_id=...).

Nothing in the existing POST /payments/v1/checkout-sessions/ flow is
touched; this view only *imports* its helpers and the session models.
"""
import re
import time
from decimal import Decimal, InvalidOperation

from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import escape
from django.views import View

from payments.api.v1.checkout_sessions import (
    TEST_MODE_KEY,
    TEST_STATUS_KEY,
    REUSABLE_SESSION_STATUSES,
    _checkout_url,
    _client_ip,
    _ensure_merchant_order,
    _expire_stale_session,
    _is_reusable_session,
    _is_test_session,
    _validate_test_order,
)
from payments.auth import merchant_order_restriction
from payments.models import CheckoutSession, MerchantInfo, OrderInfo, ShopifyOrderEvent, ShopifyPixelHit
from payments.services.shopify_pricing import find_order_payload, prepaid_amount, pricing_applies


PIXEL_MERGE_WINDOW_MINUTES = 30
# An amount-only link is a guess, so only a just-placed order may match it.
# The orders/create webhook can arrive after the click, so wait a little.
AMOUNT_GUESS_WINDOW_SECONDS = 90
AMOUNT_GUESS_ATTEMPTS = 10
AMOUNT_GUESS_WAIT_SECONDS = 0.5


def _is_paid(merchant, order_name):
    name = _norm_order(order_name)
    return bool(name) and OrderInfo.objects.filter(
        merchant=merchant, merchant_order_id__in=[name, f"#{name}"], order_status="paid"
    ).exists()


def _clean_param(value):
    """Treat unrendered Shopify Liquid as empty.

    In Checkout Blocks / app blocks Liquid PII is stripped, so the button
    URL can arrive with the literal text ``{{checkout.order_number}}`` (or a
    bare ``{{...}}`` fragment after paste corruption). That literal must not
    count as a real order id/phone/amount, otherwise the merge lookup misses
    and the fallback form is prefilled with ``{{...}}``. Return "" instead.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if "{{" in text or "}}" in text:
        return ""
    return text


def _clean_amount(value):
    """Accept Shopify money strings like '2,000.00' or 'Rs. 199.00'."""
    text = _clean_param(value).replace(",", "").strip()
    if not text:
        return ""
    # Keep only digits and one dot; drop currency symbols/spaces.
    kept = "".join(ch for ch in text if ch.isdigit() or ch == ".")
    # Guard against multiple dots from corrupted input.
    if kept.count(".") > 1:
        first, _, rest = kept.partition(".")
        kept = first + "." + rest.replace(".", "")
    return kept.strip(".")


def _norm_order(value):
    """Compare '#1001' and '1001' as the same order."""
    return str(value or "").strip().lstrip("#").strip()


def _same_amount(left, right):
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, ValueError):
        return False


def order_pay_kind(payload):
    """How the buyer can pay this Shopify order with EscroSafe, else None.

    "escrosafe": the "Pay with EscroSafe" manual method (full total).
    "cod": Cash on Delivery orders also get the thank-you button, with the COD
    fee waived (waive_fee=true on the link), so the charge is total minus shipping.
    """
    names = payload.get("payment_gateway_names")
    parts = [str(name) for name in names] if isinstance(names, list) else []
    parts.append(str(payload.get("gateway") or ""))
    text = " ".join(parts).lower()
    if "escrosafe" in text:
        return "escrosafe"
    if "cash on delivery" in text or re.search(r"\bcod\b", text):
        return "cod"
    return None


def prewarm_from_order_payload(request, merchant, payload):
    """Start the QR the moment Shopify tells us an EscroSafe order was placed.

    Called from the orders/create webhook. By the time the buyer clicks "Pay with
    EscroSafe" on the thank-you page, the session and Omniware QR already exist;
    shopify_start then finds and reuses them. Anything missing or odd (no phone, no
    pincode, an amount that cannot be worked out) is skipped: the click path still
    works exactly as before. Returns the session id or None.
    """
    order_id = _clean_param(payload.get("name"))
    if not order_id or _is_paid(merchant, order_id):
        return None
    if merchant_order_restriction(merchant):
        return None

    if pricing_applies(merchant):
        priced = prepaid_amount(payload)
        amount = str(priced) if priced is not None else ""
    else:
        amount = _clean_amount(payload.get("total_price"))
        if order_pay_kind(payload) == "cod":
            # Same rule as the thank-you button's waive_fee=true link.
            total, shipping_fee = _payload_total_and_shipping(payload)
            if total is not None and shipping_fee > 0 and total - shipping_fee > 0:
                amount = str(total - shipping_fee)
    shipping = payload.get("shipping_address") if isinstance(payload.get("shipping_address"), dict) else {}
    customer_snapshot = {
        "name": "", "phone": "", "email": "", "address": "",
        "pincode": _clean_param(shipping.get("zip")),
        "city": _clean_param(shipping.get("city")),
        "state": _clean_param(shipping.get("province")),
        "country": _clean_param(shipping.get("country")),
    }
    _apply_event_customer(customer_snapshot, payload)
    order_snapshot = {"order_id": order_id, "amount": amount, "currency": _clean_param(payload.get("currency") or "INR")[:10].upper() or "INR"}
    if not amount or not customer_snapshot["phone"] or not re.search(r"\b\d{6}\b", customer_snapshot["address"]):
        return None

    try:
        _ensure_merchant_order(merchant, customer_snapshot, order_snapshot)
    except ValueError:
        return None
    OrderInfo.objects.filter(
        merchant=merchant, merchant_order_id=order_id, payment_state="CREATED"
    ).update(order_amount=Decimal(amount))

    candidates = CheckoutSession.objects.filter(
        merchant=merchant, status__in=REUSABLE_SESSION_STATUSES, order_snapshot__order_id=order_id,
    ).order_by("-created_at")[:10]
    existing = next(
        (c for c in candidates if not _is_test_session(c) and _same_amount(c.order_snapshot.get("amount"), amount)),
        None,
    )
    if _is_reusable_session(existing):
        session = existing
    else:
        session = CheckoutSession.objects.create(
            merchant=merchant,
            merchant_key=merchant.merchant_key,
            customer_snapshot=customer_snapshot,
            order_snapshot=order_snapshot,
            page_snapshot={"title": "shopify", "url": "", "origin": ""},
            source_origin="",
            source_url="",
            customer_user_agent=request.headers.get("User-Agent", ""),
            customer_ip=_client_ip(request),
        )
    from payments.api.v1.omniware import prefetch_payment_intent

    prefetch_payment_intent(request, session.session_id)
    return session.session_id


def _pixel_order_for(request, amount_text):
    """Fill the order number from a recent pixel hit.

    Thank-you blocks strip order fields, so an amount-only button URL has
    no order id. The Customer events pixel fired at `checkout_completed`
    with the same amount from the same IP minutes earlier; use its order
    name. Returns "" when nothing matches: the form then asks the buyer.
    """
    amount_text = _clean_amount(amount_text)
    if not amount_text:
        return ""
    try:
        want = Decimal(amount_text)
    except (InvalidOperation, ValueError):
        return ""
    ip = _client_ip(request)
    since = timezone.now() - timezone.timedelta(minutes=PIXEL_MERGE_WINDOW_MINUTES)
    hits = ShopifyPixelHit.objects.filter(created_at__gte=since).order_by("-created_at")[:25]
    for hit in hits:
        if ip and hit.customer_ip and str(hit.customer_ip) != str(ip):
            continue
        try:
            if Decimal(_clean_amount(hit.amount)) != want:
                continue
        except (InvalidOperation, ValueError):
            continue
        return hit.order_name or hit.order_id
    return ""


def _recent_events():
    since = timezone.now() - timezone.timedelta(minutes=PIXEL_MERGE_WINDOW_MINUTES)
    return ShopifyOrderEvent.objects.filter(created_at__gte=since).order_by("-created_at")[:25]


def _event_payload_parts(payload):
    """Split a stored order payload into order name, name, phone, address."""
    payload = payload if isinstance(payload, dict) else {}
    customer = payload.get("customer") if isinstance(payload.get("customer"), dict) else {}
    shipping = payload.get("shipping_address") if isinstance(payload.get("shipping_address"), dict) else {}
    if not shipping:
        billing = payload.get("billing_address") if isinstance(payload.get("billing_address"), dict) else {}
        shipping = billing
    name = str(payload.get("name") or payload.get("order_number") or payload.get("id") or "").strip()
    customer_name = (str(customer.get("first_name") or "") + " " + str(customer.get("last_name") or "")).strip()
    phone = (
        str(payload.get("phone") or "").strip()
        or str(customer.get("phone") or "").strip()
        or str(shipping.get("phone") or "").strip()
    )
    address = " ".join(
        str(shipping.get(key) or "").strip()
        for key in ("address1", "address2", "city", "province", "zip", "country")
    )
    address = " ".join(address.split())
    return name, customer_name, phone, address


def _find_event_by_order(order_id):
    """Return the stored payload for one exact order number, else None."""
    order_id = _norm_order(_clean_param(order_id))
    if not order_id:
        return None
    for event in _recent_events():
        payload = event.payload if isinstance(event.payload, dict) else {}
        names = {
            _norm_order(payload.get("name")),
            _norm_order(payload.get("order_number")),
            _norm_order(payload.get("id")),
        }
        if order_id in names:
            return payload
    return None


def _payload_total_and_shipping(payload):
    """Return (total, shipping) from a stored order payload, else (None, 0)."""
    try:
        total = Decimal(_clean_amount(payload.get("total_price")))
    except (InvalidOperation, ValueError):
        return None, Decimal("0")
    shipping = Decimal("0")
    lines = payload.get("shipping_lines")
    if isinstance(lines, list):
        for line in lines:
            if isinstance(line, dict):
                try:
                    shipping += Decimal(_clean_amount(line.get("price")))
                except (InvalidOperation, ValueError):
                    continue
    return total, shipping


def _matches_amount(payload, want, merchant=None):
    """Check one stored order payload against the button amount.

    Accepts the full COD total AND the prepaid figure (total minus
    shipping), because the thank-you button offers the no-fee price while
    the webhook stores the full COD total.
    """
    total, shipping = _payload_total_and_shipping(payload)
    if total is None:
        return False
    if total == want:
        return True
    if pricing_applies(merchant) and prepaid_amount(payload) == want:
        return True
    return shipping > 0 and (total - shipping) == want


def _find_event_by_amount_ip(request, amount_text, merchant):
    """Return (order name, payload) for the latest same-amount COD order.

    Last resort only: the pixel gave nothing and the URL carries amount
    alone (Blocks strips order id, and the pixel may not fire). First pass
    prefers the same buyer IP, but the order webhook arrives from Shopify's
    server IP so it never equals the buyer IP. Second pass therefore drops
    the IP check and takes the newest same-amount event, because the COD
    webhook already captured the full customer record and the button click
    follows within minutes. Same-amount orders can collide, so the newest
    wins and distinct test amounts avoid confusion.
    """
    try:
        want = Decimal(_clean_amount(amount_text))
    except (InvalidOperation, ValueError):
        return None, None
    since = timezone.now() - timezone.timedelta(seconds=AMOUNT_GUESS_WINDOW_SECONDS)
    events = [
        event for event in ShopifyOrderEvent.objects.filter(created_at__gte=since).order_by("-created_at")[:25]
        if not _is_paid(merchant, _event_payload_parts(event.payload)[0])
    ]
    ip = _client_ip(request)
    for event in events:
        if ip and event.customer_ip and str(event.customer_ip) != str(ip):
            continue
        payload = event.payload if isinstance(event.payload, dict) else {}
        if not _matches_amount(payload, want, merchant):
            continue
        name, _, _, _ = _event_payload_parts(payload)
        if name:
            return name, payload
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if not _matches_amount(payload, want, merchant):
            continue
        name, _, _, _ = _event_payload_parts(payload)
        if name:
            return name, payload
    return None, None


def _apply_event_customer(customer_snapshot, payload):
    """Fill empty name/phone/email/address fields from a stored order payload."""
    customer = payload.get("customer") if isinstance(payload.get("customer"), dict) else {}
    email = str(payload.get("email") or customer.get("email") or "").strip()
    if email and not customer_snapshot["email"]:
        customer_snapshot["email"] = email
    _, customer_name, phone, address = _event_payload_parts(payload)
    if customer_name and not customer_snapshot["name"]:
        customer_snapshot["name"] = customer_name
    if phone and not customer_snapshot["phone"]:
        customer_snapshot["phone"] = phone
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
    """Fallback when Shopify did not pass order data: customer fills the
    few fields shown on their Thank you page (order number is on screen)."""
    def val(name):
        raw = str(query.get(name) or "")
        if "{{" in raw or "}}" in raw:
            raw = ""
        if name == "amount":
            raw = _clean_amount(raw)
        return escape(raw)

    fields = (
        ("order_id", "Shopify order number (on your Thank you page)", True),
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
        f"<p>Still needed: <b>{escape(', '.join(missing))}</b>. "
        "Copy the order number from your Shopify Thank you page.</p>"
        f"<form method='get'>{hidden}{inputs}"
        "<button type='submit' style='margin-top:14px;padding:12px;width:100%;"
        "border:0;border-radius:8px;background:#173d38;color:#fff;font-size:16px'>"
        "Pay with EscroSafe</button></form></body></html>"
    )


def _phone_form(query):
    """Slim form: order and amount already known, only phone is missing.

    Keeps every current query param as hidden input so the resubmit
    carries order id and amount back and jumps straight to QR.
    """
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


class ShopifyStartView(View):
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

        address = _clean_param(query.get("address"))
        pincode = _clean_param(query.get("pincode"))
        if pincode and pincode not in address:
            address = (address + " " + pincode).strip()

        customer_snapshot = {
            "name": _clean_param(query.get("name")),
            "phone": _clean_param(query.get("phone")),
            "email": _clean_param(query.get("email")),
            "address": address,
            "pincode": pincode,
            "city": _clean_param(query.get("city")),
            "state": _clean_param(query.get("state")),
            "country": _clean_param(query.get("country")),
        }
        order_snapshot = {
            "order_id": _clean_param(query.get("order_id")),
            "amount": _clean_amount(query.get("amount")),
            "currency": _clean_param(query.get("currency") or "INR")[:10].upper() or "INR",
        }
        page_snapshot = {"title": "shopify", "url": "", "origin": ""}
        source_origin = str(query.get("source_origin") or "")[:255]
        source_url = str(query.get("source_url") or request.META.get("HTTP_REFERER") or "")
        order_id = order_snapshot["order_id"]
        if not order_id:
            order_id = _pixel_order_for(request, order_snapshot["amount"])
            if _is_paid(merchant, order_id):
                order_id = ""
            order_snapshot["order_id"] = order_id
        payload = _find_event_by_order(order_id) if order_id else None
        if payload is None and not order_id and order_snapshot["amount"]:
            for attempt in range(AMOUNT_GUESS_ATTEMPTS):
                if attempt:
                    time.sleep(AMOUNT_GUESS_WAIT_SECONDS)
                order_id, payload = _find_event_by_amount_ip(request, order_snapshot["amount"], merchant)
                if order_id:
                    break
            order_snapshot["order_id"] = order_id or ""
        if not test_mode and _is_paid(merchant, order_id):
            return _error_page(f"Order {order_id} is already paid.", status=409)
        # With pricing rules on, the amount comes from the Shopify order and
        # never from the link, which the buyer can edit.
        priced = None
        if order_id and not test_mode and pricing_applies(merchant):
            for attempt in range(AMOUNT_GUESS_ATTEMPTS):
                if attempt:
                    time.sleep(AMOUNT_GUESS_WAIT_SECONDS)
                payload = find_order_payload(order_id, merchant)
                if payload is not None:
                    break
            priced = prepaid_amount(payload) if payload is not None else None
            if priced is None:
                return _error_page("This order has not reached us yet. Wait a few seconds and reload.", status=409)
            order_snapshot["amount"] = str(priced)

        if payload is not None:
            _apply_event_customer(customer_snapshot, payload)
            if priced is None and str(query.get("waive_fee") or "").lower() == "true":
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
                # An earlier unpaid visit, or the order-webhook pre-warm, may have saved
                # another amount: the amount on this link is the one to charge.
                OrderInfo.objects.filter(
                    merchant=merchant, merchant_order_id=order_snapshot["order_id"], payment_state="CREATED"
                ).update(order_amount=Decimal(str(priced if priced is not None else order_snapshot["amount"])))
        except ValueError as error:
            return _error_page(str(error), status=400)

        existing_session = None
        if order_id:
            candidates = CheckoutSession.objects.filter(
                merchant=merchant,
                status__in=REUSABLE_SESSION_STATUSES,
                order_snapshot__order_id=order_id,
            )
            existing_session = next(
                (
                    candidate
                    for candidate in candidates.order_by("-created_at")[:10]
                    if _is_test_session(candidate) == test_mode
                    and _same_amount(candidate.order_snapshot.get("amount"), order_snapshot["amount"])
                ),
                None,
            )

        if _is_reusable_session(existing_session):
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

        if not test_mode:
            # Warm the QR now so it is usually ready by the time the page loads.
            from payments.api.v1.omniware import prefetch_payment_intent

            prefetch_payment_intent(request, session.session_id)

        checkout_base_url = str(query.get("checkout_base_url") or "").strip() or None
        target = _checkout_url(session.session_id, checkout_base_url)
        response = HttpResponse(status=302)
        response["Location"] = target
        return response
