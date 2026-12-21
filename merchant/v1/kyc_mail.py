"""Automated vendor-KYC approval mail to the Omniware onboarding team.

Omniware keeps every API-created vendor non-approved until their team clears
the KYC. Without that approval every split settlement fails, so right after
our backend creates (or modifies) the vendor via the gateway we mail the
complete KYC to support@omniware.in with Rohith in cc. Approval itself is
tracked separately by polling ``vendorstatus``; this module only tracks the
mail send on the vendor profile, never the gateway decision.

Privacy: the full PAN and bank details go in the mail because Omniware asked
for the complete KYC at their own support mailbox (the same values already
travel to them inside the ``addvendor`` API call). The Aadhaar number is
never mailed and never stored -- the settings form promises it is sent
directly to Omniware and not retained, so the mail only notes that it was
submitted through the API when Bharat QR was requested.
"""
import logging

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone


logger = logging.getLogger(__name__)

DEFAULT_KYC_TO = "support@omniware.in"


def kyc_approval_recipients():
    """Return the (to, cc) address lists; comma-separated values allowed."""
    to_raw = getattr(settings, "OMNIWARE_KYC_TO", DEFAULT_KYC_TO) or ""
    cc_raw = getattr(settings, "OMNIWARE_KYC_CC", "") or ""
    to_list = [part.strip() for part in str(to_raw).split(",") if part.strip()]
    cc_list = [part.strip() for part in str(cc_raw).split(",") if part.strip()]
    return to_list, cc_list


def build_kyc_approval_email(profile, merchant, provider_payload, method, account_id=""):
    """Return (subject, plain-text body) with the complete vendor KYC."""
    vendor_code = str(provider_payload.get("vendor_code") or profile.vendor_code or "")
    subject = f"Vendor KYC approval request - {vendor_code} ({merchant.merchant_name})"
    if method == "bank":
        settlement_lines = [
            "Settlement method: bank transfer",
            f"Account holder: {provider_payload.get('account_name', '')}",
            f"Account number: {provider_payload.get('account_number', '')}",
            f"IFSC: {provider_payload.get('ifsc_code', '')}",
            f"Bank: {provider_payload.get('bank_name', '')}",
            f"Branch: {provider_payload.get('bank_branch', '')}",
        ]
    else:
        settlement_lines = [
            "Settlement method: UPI",
            f"UPI ID: {provider_payload.get('upi_id', '')}",
        ]
    if provider_payload.get("activate_bharat_qr"):
        settlement_lines.append("Bharat QR requested: yes (Aadhaar submitted via the addvendor API call)")
    else:
        settlement_lines.append("Bharat QR requested: no")
    lines = [
        "Hi Omniware team,",
        "",
        "Please approve the vendor below for split settlement on EscroSafe.",
        "This vendor was created via the addvendor API and is awaiting approval.",
        "",
        f"EscroSafe merchant: {merchant.merchant_name} (id {merchant.id})",
        f"Merchant contact: {merchant.merchant_email} / {merchant.merchant_phone}",
        f"Vendor code: {vendor_code}",
        f"Omniware account id: {account_id or profile.provider_account_id}",
        f"Vendor name: {provider_payload.get('vendor_name', '')}",
        f"Vendor contact email: {provider_payload.get('vendor_contact_email', '')}",
        f"Vendor contact phone: {provider_payload.get('vendor_contact_num', '')}",
        f"Vendor address: {provider_payload.get('vendor_contact_address', '')}",
        f"Vendor PAN: {provider_payload.get('vendor_pan', '')}",
        *settlement_lines,
        "",
        "Thanks,",
        "EscroSafe automated onboarding",
    ]
    return subject, "\n".join(lines)


def try_send_vendor_kyc_email(profile, merchant, provider_payload, method, account_id=""):
    """Send the approval mail; never raises.

    Returns a small JSON-serialisable result dict (status/to/cc/sent_at or
    error) that the caller stores on the profile. Only addresses and the
    outcome are stored -- never the KYC values themselves.
    """
    to_list, cc_list = kyc_approval_recipients()
    base = {
        "to": to_list,
        "cc": cc_list,
        "backend": getattr(settings, "EMAIL_BACKEND", ""),
    }
    if not to_list:
        return {**base, "status": "skipped", "error": "OMNIWARE_KYC_TO is not configured.", "sent_at": None}
    subject, body = build_kyc_approval_email(profile, merchant, provider_payload, method, account_id=account_id)
    from_email = getattr(settings, "OMNIWARE_KYC_FROM", "") or getattr(settings, "DEFAULT_FROM_EMAIL", "")
    try:
        EmailMessage(subject, body, from_email, to_list, cc=cc_list).send(fail_silently=False)
    except Exception as exc:
        logger.warning(
            "Vendor KYC approval mail failed for merchant %s vendor %s: %s",
            merchant.id, profile.vendor_code, exc,
        )
        return {**base, "status": "failed", "error": str(exc), "sent_at": None}
    return {**base, "status": "sent", "error": "", "sent_at": timezone.now().isoformat()}
