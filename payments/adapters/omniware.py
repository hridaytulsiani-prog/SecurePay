import hashlib
import json
import logging
from decimal import Decimal

import requests
from django.conf import settings


logger = logging.getLogger(__name__)


class OmniwareError(Exception):
    pass


# Backwards-compatible name used by the refund service.
OmniwareRefundError = OmniwareError


def generate_hash(parameters, salt):
    values = []
    for key in sorted(parameters):
        value = parameters[key]
        if value is None:
            continue
        value = str(value).strip()
        if value:
            values.append(value)
    return hashlib.sha512("|".join([salt, *values]).encode()).hexdigest().upper()


def verify_response_hash(payload, salt):
    """Form-encoded responses (server callbacks): guide 15.2.1.1.

    Remove ``hash``, sort the remaining fields, and reuse the request
    pipe algorithm. Unchanged -- live intent requests already pass with it.
    """
    response_hash = payload.get("hash")
    if response_hash is None:
        return False
    values = dict(payload)
    values.pop("hash", None)
    return str(response_hash).upper() == generate_hash(values, salt)


def verify_json_response_hash(payload, salt):
    """JSON API responses: guide 15.2.1.2 ("check hash if response is JSON").

    ``SHA512_UPPER(salt + json_without_hash)`` where the JSON is the
    response object minus the ``hash`` field, encoded compactly
    (``json_encode($response, JSON_UNESCAPED_SLASHES)``: no spaces, slashes
    literal). Key order is the response's own order -- never sorted -- and
    a null/absent hash means "no check needed", per the guide.
    """
    if not isinstance(payload, dict) or "hash" not in payload:
        return True
    response_hash = payload.get("hash")
    if response_hash is None:
        return True
    rest = {key: value for key, value in payload.items() if key != "hash"}
    encoded = json.dumps(rest, separators=(",", ":"), ensure_ascii=True)
    calculated = hashlib.sha512((salt + encoded).encode()).hexdigest().upper()
    return str(response_hash).upper() == calculated


def _amount_for_provider(amount):
    return str(Decimal(str(amount)).quantize(Decimal("0.01")))


def _base_url():
    """Gateway root with a scheme, tolerating a bare-host env value.

    Operators commonly set ``OMNIWARE_BASE_URL=pgbiz.omniware.in`` (as shown in
    onboarding docs) while ``requests`` needs ``https://`` up front -- without
    this the first real submit explodes with MissingSchema instead of a
    readable error.
    """
    base = str(getattr(settings, "OMNIWARE_BASE_URL", "") or "").strip().rstrip("/")
    if base and "://" not in base:
        base = f"https://{base}"
    return base


def _post_form(endpoint, payload):
    """POST a hash-signed form and return ``(request_form, response_payload)``.

    Hash rule, learned the hard way: Omniware's JSON APIs (payments and
    vendors alike) answer with bare ``{"data": ...}`` and usually NO ``hash``
    field -- the signed hash only rides on callbacks and form posts. So we
    verify a hash when one is present, accept its absence, and instead fail
    loudly when the body is not JSON at all (typically a wrong URL serving
    an HTML page, which used to surface as a bogus "hash failed" error).
    """
    api_key = getattr(settings, "OMNIWARE_API_KEY", "")
    salt = getattr(settings, "OMNIWARE_SALT", "")
    if not api_key:
        raise OmniwareRefundError("OMNIWARE_API_KEY is not configured")
    if not salt:
        raise OmniwareRefundError("OMNIWARE_SALT is not configured")

    base_url = _base_url()
    if not base_url:
        raise OmniwareRefundError("OMNIWARE_BASE_URL is not configured")
    form = {"api_key": api_key, **payload}
    form["hash"] = generate_hash(form, salt)
    try:
        response = requests.post(
            f"{base_url}{endpoint}",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=35,
        )
    except requests.RequestException as exc:
        raise OmniwareRefundError(f"Could not reach Omniware at {base_url}: {exc}") from exc
    raw_text = response.text or ""
    try:
        response_payload = response.json()
        parsed_json = True
    except ValueError:
        response_payload = {"raw": raw_text[:1000]}
        parsed_json = False

    if not response.ok:
        raise OmniwareRefundError(
            f"Omniware request failed: HTTP {response.status_code}, body={raw_text[:500]}"
        )
    if isinstance(response_payload, dict) and response_payload.get("error"):
        error = response_payload["error"]
        raise OmniwareRefundError(error.get("message") if isinstance(error, dict) else str(error))
    if not parsed_json or not isinstance(response_payload, dict):
        logger.warning(
            "Omniware %s returned non-JSON (HTTP %s, content-type=%s): %.200s",
            endpoint, response.status_code, response.headers.get("Content-Type"), raw_text,
        )
        raise OmniwareRefundError(
            f"Omniware returned a non-JSON response (HTTP {response.status_code}, "
            f"content-type={response.headers.get('Content-Type')}): {raw_text[:200]}"
        )
    # JSON APIs verify per guide 15.2.1.2 (salt + compact JSON without hash),
    # not with the form/callback pipe algorithm -- the old call hashed the
    # Python repr of nested objects and could never match.
    if "hash" in response_payload and not verify_json_response_hash(response_payload, salt):
        logger.warning("Omniware %s response hash mismatch: %s", endpoint, response_payload)
        raise OmniwareRefundError("Omniware response hash verification failed")

    return form, response_payload


def create_payment_request(payload):
    """Create an Omniware hosted-payment URL using only server-side secrets."""
    return _post_form(
        getattr(settings, "OMNIWARE_PAYMENT_URL_ENDPOINT", "/v2/getpaymentrequesturl"),
        payload,
    )


def build_payment_request_form(payload):
    """Sign a direct ``v2/paymentrequest`` form without sending it.

    Returns ``(action_url, fields)`` where ``fields`` already includes
    ``api_key`` and the hash. The buyer browser must POST the fields to the
    action URL -- a GET on it does not open the payment page. Salt never
    leaves the server; only the computed hash is exposed.
    """
    api_key = getattr(settings, "OMNIWARE_API_KEY", "")
    salt = getattr(settings, "OMNIWARE_SALT", "")
    if not api_key:
        raise OmniwareRefundError("OMNIWARE_API_KEY is not configured")
    if not salt:
        raise OmniwareRefundError("OMNIWARE_SALT is not configured")

    base_url = _base_url()
    if not base_url:
        raise OmniwareRefundError("OMNIWARE_BASE_URL is not configured")
    endpoint = getattr(settings, "OMNIWARE_PAYMENT_REQUEST_ENDPOINT", "/v2/paymentrequest")
    form = {"api_key": api_key, **payload}
    form["hash"] = generate_hash(form, salt)
    return f"{base_url}{endpoint}", form


def create_payment_intent(payload):
    """Mint a per-order UPI intent / Scan-QR (Fetch Intent URL API).

    Same request shape as getpaymentrequesturl; answers
    ``{"data": {"upi_intent_url": "upi://pay?...", "qr_code": "data:image/png;base64,..."|null, ...}}``.
    Note: the base64 QR image is only returned once Omniware enables it for
    the merchant account -- callers must handle qr_code being null.
    """
    return _post_form(
        getattr(settings, "OMNIWARE_PAYMENT_INTENT_ENDPOINT", "/v2/getpaymentrequestintenturl"),
        payload,
    )


def get_payment_status(provider_order_id):
    return _post_form(
        getattr(settings, "OMNIWARE_PAYMENT_STATUS_ENDPOINT", "/v2/paymentstatus"),
        {"order_id": provider_order_id},
    )


def add_vendor(payload):
    return _post_form(
        getattr(settings, "OMNIWARE_ADD_VENDOR_ENDPOINT", "/v2/addvendor"),
        payload,
    )


def modify_vendor(payload):
    return _post_form(
        getattr(settings, "OMNIWARE_MODIFY_VENDOR_ENDPOINT", "/v2/modifyvendor"),
        payload,
    )


def get_vendor_status(vendor_code):
    return _post_form(
        getattr(settings, "OMNIWARE_VENDOR_STATUS_ENDPOINT", "/v2/vendorstatus"),
        {"vendor_code": vendor_code},
    )


def split_transaction(payload):
    """Fire the per-transaction split after the confirmation window.

    Called once per transaction when TAT expires (actual delivery +
    SETTLEMENT_CONFIRMATION_HOURS with no return/cancel flag). Omniware
    settles to the vendors on the next working day.

    Spec (split-settlement API of this gateway family): exactly four form
    fields -- api_key, order_id (provider order id), split_info JSON of
    {"vendors": [{"vendor_code", "vendor_amount"}]}, and hash computed as
    strtoupper(sha512(salt|api_key|order_id|split_info)). No extra fields:
    the generic all-fields hash used by the other APIs does NOT apply here.

    With OMNIWARE_SPLIT_MOCK=true the call is simulated (accepted) so the
    whole TAT flow proves end-to-end without touching real money.
    """
    if getattr(settings, "OMNIWARE_SPLIT_MOCK", False):
        logger.warning("OMNIWARE_SPLIT_MOCK is on: split not sent, simulated as accepted.")
        return payload, {
            "status": "accepted",
            "mock": True,
            "message": "Simulated split acceptance (OMNIWARE_SPLIT_MOCK=true).",
        }
    api_key = getattr(settings, "OMNIWARE_API_KEY", "")
    salt = getattr(settings, "OMNIWARE_SALT", "")
    if not api_key:
        raise OmniwareRefundError("OMNIWARE_API_KEY is not configured")
    if not salt:
        raise OmniwareRefundError("OMNIWARE_SALT is not configured")
    base_url = _base_url()
    if not base_url:
        raise OmniwareRefundError("OMNIWARE_BASE_URL is not configured")
    info_field = getattr(settings, "OMNIWARE_SPLIT_INFO_FIELD", "split_info")
    form = {
        "api_key": api_key,
        "order_id": str(payload.get("order_id") or ""),
        info_field: str(payload.get(info_field) or ""),
    }
    if not form["order_id"]:
        raise OmniwareRefundError("Provider order id is required for split")
    if not form[info_field]:
        raise OmniwareRefundError("The Split Info field is required.")
    form["hash"] = generate_hash(
        {"api_key": form["api_key"], "order_id": form["order_id"], info_field: form[info_field]},
        salt,
    )
    try:
        response = requests.post(
            f"{base_url}{getattr(settings, 'OMNIWARE_SPLIT_ENDPOINT', '/v2/splitsettlementrequest')}",
            data=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=35,
        )
    except requests.RequestException as exc:
        raise OmniwareRefundError(f"Could not reach Omniware at {base_url}: {exc}") from exc
    raw_text = response.text or ""
    try:
        response_payload = response.json()
    except ValueError:
        response_payload = {"raw": raw_text[:1000]}
    if not response.ok:
        raise OmniwareRefundError(
            f"Omniware request failed: HTTP {response.status_code}, body={raw_text[:500]}"
        )
    if isinstance(response_payload, dict) and response_payload.get("error"):
        error = response_payload["error"]
        raise OmniwareRefundError(error.get("message") if isinstance(error, dict) else str(error))
    return form, response_payload


def get_settlements(payload):
    """Pull merchant-level settlement batches (guide section 10.1)."""
    return _post_form(
        getattr(settings, "OMNIWARE_SETTLEMENT_ENDPOINT", "/v2/getsettlements"),
        payload,
    )


def get_settlement_details(payload):
    """Pull transaction-level settlement rows (guide section 10.2)."""
    return _post_form(
        getattr(settings, "OMNIWARE_SETTLEMENT_DETAILS_ENDPOINT", "/v2/getsettlementdetails"),
        payload,
    )


def create_refund(refund_request):
    payment_id = refund_request.provider_payment_id or refund_request.order.pa_payment_id
    if not payment_id:
        raise OmniwareRefundError("Provider payment id is required for refund")

    payload = {
        "transaction_id": payment_id,
        "merchant_refund_id": refund_request.refund_reference[:30],
        "amount": _amount_for_provider(refund_request.amount),
        "description": refund_request.reason,
    }
    return _post_form(getattr(settings, "OMNIWARE_REFUND_ENDPOINT", "/v2/refundrequest"), payload)


def get_refund_status(refund_request):
    payment_id = refund_request.provider_payment_id or refund_request.order.pa_payment_id
    if not payment_id:
        raise OmniwareRefundError("Provider payment id is required for refund status")
    payload = {"transaction_id": payment_id}
    if refund_request.order.merchant_order_id:
        payload["merchant_order_id"] = refund_request.order.merchant_order_id
    return _post_form(getattr(settings, "OMNIWARE_REFUND_STATUS_ENDPOINT", "/v2/refundstatus"), payload)
