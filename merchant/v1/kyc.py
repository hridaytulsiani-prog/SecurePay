import hashlib
import logging
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from merchant.v1.kyc_mail import try_send_vendor_kyc_email
from payments.adapters.omniware import OmniwareError, add_vendor, get_vendor_status, modify_vendor
from payments.auth import get_merchant_from_session_token
from payments.models import MerchantProviderProfile


PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
PHONE_RE = re.compile(r"^[6-9][0-9]{9}$")
AADHAAR_RE = re.compile(r"^[0-9]{12}$")

logger = logging.getLogger(__name__)


def _clean(value):
    return str(value or "").strip()


def _clean_phone(value):
    """Normalize an Indian mobile number before validation.

    Vendors type numbers the way they dial them — "+91 98765 43210",
    "09876543210", "98765-43210" — so strip the country code / trunk prefix
    and separators instead of rejecting a correct number.
    """
    num = re.sub(r"\D", "", _clean(value))
    if num.startswith("91") and len(num) == 12:
        num = num[2:]
    elif num.startswith("0") and len(num) == 11:
        num = num[1:]
    return num


def _mask(value, visible=4):
    value = _clean(value)
    if not value:
        return ""
    return "*" * max(0, len(value) - visible) + value[-visible:]


def _mask_upi(value):
    value = _clean(value)
    if "@" not in value:
        return _mask(value)
    name, handle = value.split("@", 1)
    visible = name[:2]
    return f"{visible}{'*' * max(3, len(name) - 2)}@{handle}"


def _vendor_code(merchant):
    digest = hashlib.sha256(merchant.merchant_key.encode()).hexdigest()[:10].upper()
    return f"ESP{merchant.id}{digest}"[:30]


def _merchant(request):
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return get_merchant_from_session_token(token)


def _is_mock():
    return settings.DEBUG and getattr(settings, "PAYMENT_PROVIDER", "") == "mock_omniware"


def _provider_error_response(exc):
    """Map a live Omniware failure to the right HTTP status.

    The gateway distinguishes user-fixable states ("Vendor code already
    exists", unknown vendor code) from transport failures with plain-text
    messages, so match those instead of returning 502 for everything.
    """
    message = str(exc) or "Omniware request failed."
    lowered = message.lower()
    if "already exists" in lowered:
        return Response(
            {"error": f"{message} Refresh the existing KYC status or use modify instead of submitting again."},
            status=status.HTTP_409_CONFLICT,
        )
    if any(hint in lowered for hint in ("does not exist", "do not exist", "not found", "no such vendor", "invalid vendor")):
        return Response(
            {"error": f"{message} The vendor is not registered with Omniware yet."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return Response({"error": message}, status=status.HTTP_502_BAD_GATEWAY)


def _profile_payload(profile, merchant):
    details = profile.provider_response if isinstance(profile.provider_response, dict) else {}
    return {
        "status": profile.vendor_status,
        "vendor_code": profile.vendor_code,
        "provider_account_id": profile.provider_account_id,
        "submitted_at": profile.submitted_at.isoformat() if profile.submitted_at else None,
        "approved_at": profile.approved_at.isoformat() if profile.approved_at else None,
        "details": details.get("submitted_details", {}),
        "provider_message": details.get("message", ""),
        "vendor_approved": details.get("vendor_approved", ""),
        "bank_approved": details.get("bank_approved", ""),
        "qr_code": details.get("qr_code", ""),
        "kyc_email": details.get("kyc_email", {}),
        "mock": _is_mock(),
        "can_submit": profile.vendor_status in {
            MerchantProviderProfile.STATUS_NOT_SUBMITTED,
            MerchantProviderProfile.STATUS_REJECTED,
        },
        "defaults": {
            "vendor_name": merchant.merchant_name,
            "vendor_contact_email": merchant.merchant_email,
            "vendor_contact_num": merchant.merchant_phone,
            "vendor_contact_address": merchant.merchant_address,
        },
    }


def _clean_gateway_name(value):
    """Names as Omniware accepts them: letters, numbers, spaces.

    Legal names routinely contain "M/s", "&", ".", "-" (e.g. "M/s Sharma &
    Sons Pvt. Ltd." or "Merchant-1002") which the gateway rejects with
    GEN-INVALID-PARAMS, so collapse those to spaces here instead of failing
    the submit. The masked submitted-details record keeps exactly what was
    sent.
    """
    name = re.sub(r"[^A-Za-z0-9 ]+", " ", _clean(value))
    return re.sub(r"\s+", " ", name).strip()


def _validated_submission(data):
    payload = {
        "vendor_name": _clean_gateway_name(data.get("vendor_name")),
        "vendor_contact_email": _clean(data.get("vendor_contact_email")).lower(),
        "vendor_contact_num": _clean_phone(data.get("vendor_contact_num")),
        "vendor_contact_address": _clean(data.get("vendor_contact_address")),
        "vendor_pan": _clean(data.get("vendor_pan")).upper(),
    }
    if not payload["vendor_name"]:
        raise ValueError("Vendor name is required.")
    try:
        validate_email(payload["vendor_contact_email"])
    except ValidationError as exc:
        raise ValueError("Enter a valid vendor email address.") from exc
    if not PHONE_RE.fullmatch(payload["vendor_contact_num"]):
        raise ValueError(
            "Enter the vendor's 10-digit mobile number starting with 6, 7, 8 or 9. "
            "This is the number Omniware will contact for payouts and can differ from the signup contact number."
        )
    if not payload["vendor_contact_address"]:
        raise ValueError("Registered business address is required.")
    if not payload["vendor_pan"]:
        raise ValueError("Vendor PAN is required.")
    if not PAN_RE.fullmatch(payload["vendor_pan"]):
        raise ValueError("Enter PAN in the format ABCDE1234F.")

    method = _clean(data.get("settlement_method")).lower()
    if method not in {"bank", "upi"}:
        raise ValueError("Choose bank account or UPI for settlement.")
    if method == "bank":
        bank = {
            "account_name": _clean_gateway_name(data.get("account_name")),
            "account_number": re.sub(r"\s", "", _clean(data.get("account_number"))),
            "ifsc_code": _clean(data.get("ifsc_code")).upper(),
            "bank_name": _clean(data.get("bank_name")),
            "bank_branch": _clean(data.get("bank_branch")),
        }
        if not bank["account_name"] or not bank["account_number"] or not bank["bank_name"]:
            raise ValueError("Account holder, account number, and bank name are required.")
        if not bank["bank_branch"]:
            raise ValueError("Bank branch is required for bank settlement (Omniware needs it when no UPI ID is given).")
        if not bank["account_number"].isdigit() or not 6 <= len(bank["account_number"]) <= 50:
            raise ValueError("Enter a valid bank account number.")
        if not IFSC_RE.fullmatch(bank["ifsc_code"]):
            raise ValueError("Enter a valid IFSC code.")
        payload.update(bank)
    else:
        upi_id = _clean(data.get("upi_id")).lower()
        if not re.fullmatch(r"[^\s@]{2,}@[A-Za-z0-9._-]{2,}", upi_id):
            raise ValueError("Enter a valid UPI ID.")
        payload["upi_id"] = upi_id

    activate_qr = bool(data.get("activate_bharat_qr"))
    aadhaar = re.sub(r"\D", "", _clean(data.get("aadhar_number")))
    if activate_qr:
        if not AADHAAR_RE.fullmatch(aadhaar):
            raise ValueError("A 12-digit Aadhaar number is required for Bharat QR.")
        payload["activate_bharat_qr"] = "y"
        payload["aadhar_number"] = aadhaar
    return payload, method, activate_qr


def _safe_submission(payload, method, activate_qr):
    details = {
        "vendor_name": payload["vendor_name"],
        "vendor_contact_email": payload["vendor_contact_email"],
        "vendor_contact_num": payload["vendor_contact_num"],
        "vendor_contact_address": payload["vendor_contact_address"],
        "vendor_pan_masked": _mask(payload.get("vendor_pan")),
        "settlement_method": method,
        "account_name": payload.get("account_name", ""),
        "account_number_masked": _mask(payload.get("account_number")),
        "ifsc_code": payload.get("ifsc_code", ""),
        "bank_name": payload.get("bank_name", ""),
        "bank_branch": payload.get("bank_branch", ""),
        "upi_id_masked": _mask_upi(payload.get("upi_id")),
        "bharat_qr_requested": activate_qr,
    }
    return details


class MerchantKYCView(APIView):
    def get(self, request):
        merchant = _merchant(request)
        if not merchant:
            return Response({"error": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)
        profile, _created = MerchantProviderProfile.objects.get_or_create(merchant=merchant)
        return Response(_profile_payload(profile, merchant))

    def post(self, request):
        merchant = _merchant(request)
        if not merchant:
            return Response({"error": "Authentication required."}, status=status.HTTP_401_UNAUTHORIZED)
        profile, _created = MerchantProviderProfile.objects.get_or_create(merchant=merchant)
        action = _clean(request.data.get("action") or "submit").lower()

        if action in {"mock_approve", "mock_reject"}:
            if not _is_mock():
                return Response({"error": "Mock status controls are disabled."}, status=status.HTTP_403_FORBIDDEN)
            if profile.vendor_status != MerchantProviderProfile.STATUS_PENDING:
                return Response({"error": "Only a pending submission can be reviewed."}, status=status.HTTP_409_CONFLICT)
            if action == "mock_approve":
                profile.vendor_status = MerchantProviderProfile.STATUS_APPROVED
                profile.approved_at = timezone.now()
                message = "Mock Omniware vendor approved."
            else:
                profile.vendor_status = MerchantProviderProfile.STATUS_REJECTED
                profile.approved_at = None
                message = "Mock Omniware vendor rejected. Update the details and resubmit."
            profile.provider_response = {**(profile.provider_response or {}), "message": message}
            profile.save(update_fields=["vendor_status", "approved_at", "provider_response", "updated_at"])
            return Response(_profile_payload(profile, merchant))

        if action == "refresh":
            if not profile.vendor_code:
                return Response({"error": "Submit KYC before checking its status."}, status=status.HTTP_400_BAD_REQUEST)
            if _is_mock():
                return Response(_profile_payload(profile, merchant))
            try:
                _request_payload, provider_response = get_vendor_status(profile.vendor_code)
            except OmniwareError as exc:
                logger.warning("Omniware vendor status check failed for merchant %s vendor_code %s: %s", merchant.id, profile.vendor_code, exc)
                return _provider_error_response(exc)
            data = provider_response.get("data", {}) if isinstance(provider_response, dict) else {}
            approved = str(data.get("vendor_approved") or "").lower() == "y"
            if approved:
                profile.vendor_status = MerchantProviderProfile.STATUS_APPROVED
                profile.approved_at = timezone.now()
                message = "Omniware vendor approved. Shipments and payouts are enabled."
            elif profile.vendor_status == MerchantProviderProfile.STATUS_APPROVED:
                # Was approved before and the gateway now reports non-approved:
                # Omniware disapproved the vendor in its dashboard.
                profile.vendor_status = MerchantProviderProfile.STATUS_REJECTED
                profile.approved_at = None
                message = "Omniware disapproved this vendor. Update the details and resubmit."
            else:
                profile.vendor_status = MerchantProviderProfile.STATUS_PENDING
                profile.approved_at = None
                message = "Omniware review is pending."
            bank_accounts = data.get("bank_accounts") or []
            first_account = bank_accounts[0] if isinstance(bank_accounts, list) and bank_accounts else {}
            if not isinstance(first_account, dict):
                first_account = {}
            profile.provider_account_id = str(first_account.get("account_id") or profile.provider_account_id)
            profile.provider_response = {
                **(profile.provider_response or {}),
                "message": message,
                "vendor_approved": str(data.get("vendor_approved") or ""),
                "bank_approved": str(first_account.get("bank_approved") or ""),
                "qr_code": data.get("qr_code") or (profile.provider_response or {}).get("qr_code", ""),
            }
            profile.save()
            logger.info(
                "Omniware vendor status refresh for merchant %s vendor_code %s: %s (gateway approved=%s)",
                merchant.id, profile.vendor_code, profile.vendor_status, data.get("vendor_approved"),
            )
            return Response(_profile_payload(profile, merchant))

        if action == "resend_kyc_email":
            if not profile.vendor_code:
                return Response({"error": "Submit KYC before resending the approval mail."}, status=status.HTTP_400_BAD_REQUEST)
            if profile.vendor_status == MerchantProviderProfile.STATUS_APPROVED:
                return Response({"error": "This vendor is already approved; no approval mail is needed."}, status=status.HTTP_409_CONFLICT)
            try:
                provider_payload, method, _activate_qr = _validated_submission(request.data)
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            provider_payload["vendor_code"] = profile.vendor_code
            mail_result = try_send_vendor_kyc_email(
                profile, merchant, provider_payload, method, account_id=profile.provider_account_id,
            )
            profile.provider_response = {**(profile.provider_response or {}), "kyc_email": mail_result}
            profile.save(update_fields=["provider_response", "updated_at"])
            body = _profile_payload(profile, merchant)
            if mail_result["status"] != "sent":
                body["warning"] = f"Approval mail could not be sent: {mail_result.get('error') or mail_result['status']}."
                return Response(body, status=status.HTTP_502_BAD_GATEWAY)
            body["message"] = "Approval mail resent to Omniware."
            return Response(body)

        if action == "modify":
            if profile.vendor_status != MerchantProviderProfile.STATUS_APPROVED or not profile.vendor_code:
                return Response(
                    {"error": "Only approved KYC details can be modified."},
                    status=status.HTTP_409_CONFLICT,
                )
            try:
                provider_payload, method, activate_qr = _validated_submission(request.data)
            except ValueError as exc:
                return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

            provider_payload["vendor_code"] = profile.vendor_code
            if profile.provider_account_id:
                # Target the exact approved account; without it the gateway
                # updates the vendor's last approved account instead.
                provider_payload["account_id"] = profile.provider_account_id
            if _is_mock():
                provider_response = {
                    "data": {
                        "code": "SUCCESS",
                        "account_id": profile.provider_account_id,
                        "message": "Updated vendor details submitted for mock Omniware reapproval.",
                    }
                }
            else:
                try:
                    _request_payload, provider_response = modify_vendor(provider_payload)
                except OmniwareError as exc:
                    logger.warning("Omniware modify_vendor failed for merchant %s vendor_code %s: %s", merchant.id, profile.vendor_code, exc)
                    return _provider_error_response(exc)

            data = provider_response.get("data", {}) if isinstance(provider_response, dict) else {}
            profile.provider_account_id = str(data.get("account_id") or profile.provider_account_id)
            profile.vendor_status = MerchantProviderProfile.STATUS_PENDING
            profile.approved_at = None
            mail_result = try_send_vendor_kyc_email(
                profile, merchant, provider_payload, method,
                account_id=str(data.get("account_id") or profile.provider_account_id),
            )
            profile.provider_response = {
                **(profile.provider_response or {}),
                "message": str(data.get("message") or "Updated vendor details submitted for Omniware reapproval."),
                "submitted_details": _safe_submission(provider_payload, method, activate_qr),
                "kyc_email": mail_result,
            }
            profile.submitted_at = timezone.now()
            profile.save(update_fields=["provider_account_id", "vendor_status", "approved_at", "provider_response", "submitted_at", "updated_at"])
            body = _profile_payload(profile, merchant)
            if mail_result["status"] != "sent":
                body["warning"] = f"KYC updated at Omniware, but the approval mail could not be sent: {mail_result.get('error') or mail_result['status']}."
            return Response(body)

        if profile.vendor_status in {MerchantProviderProfile.STATUS_PENDING, MerchantProviderProfile.STATUS_APPROVED}:
            return Response({"error": "This KYC submission is already under review or approved."}, status=status.HTTP_409_CONFLICT)
        try:
            provider_payload, method, activate_qr = _validated_submission(request.data)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        profile.vendor_code = profile.vendor_code or _vendor_code(merchant)
        provider_payload["vendor_code"] = profile.vendor_code
        if _is_mock():
            provider_response = {
                "data": {
                    "code": "SUCCESS",
                    "account_id": f"MOCK-{merchant.id}",
                    "message": "Vendor submitted to mock Omniware review.",
                }
            }
        else:
            try:
                _request_payload, provider_response = add_vendor(provider_payload)
            except OmniwareError as exc:
                logger.warning("Omniware add_vendor failed for merchant %s vendor_code %s: %s", merchant.id, profile.vendor_code, exc)
                return _provider_error_response(exc)

        data = provider_response.get("data", {}) if isinstance(provider_response, dict) else {}
        logger.info(
            "Omniware add_vendor ok for merchant %s vendor_code %s account_id %s mock=%s",
            merchant.id, profile.vendor_code, data.get("account_id"), _is_mock(),
        )
        profile.provider = "omniware"
        profile.provider_account_id = str(data.get("account_id") or "")
        profile.vendor_status = MerchantProviderProfile.STATUS_PENDING
        profile.submitted_at = timezone.now()
        profile.approved_at = None
        mail_result = try_send_vendor_kyc_email(
            profile, merchant, provider_payload, method, account_id=str(data.get("account_id") or ""),
        )
        profile.provider_response = {
            "mock": _is_mock(),
            "message": str(data.get("message") or "Submitted to Omniware for review."),
            "submitted_details": _safe_submission(provider_payload, method, activate_qr),
            "kyc_email": mail_result,
        }
        profile.save()
        body = _profile_payload(profile, merchant)
        if mail_result["status"] != "sent":
            body["warning"] = f"Submitted to Omniware, but the approval mail could not be sent: {mail_result.get('error') or mail_result['status']}."
        return Response(body, status=status.HTTP_201_CREATED)
