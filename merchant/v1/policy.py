# merchant/v1/policy.py
# Merchant refund & return policy, split into separate sections: the return
# policy, the refund policy, situation-wise refund details, and the refund
# methods the merchant offers (their own names, e.g. store credit, cashback).
# Collected once through a blocking dashboard gate after onboarding and
# editable later from Settings.
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from payments.auth import get_merchant_from_session_token

MAX_POLICY_LENGTH = 5000
MAX_METHODS = 10
MAX_METHOD_LENGTH = 80


def _merchant(request):
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return get_merchant_from_session_token(token)


def _clean(value):
    return str(value or "").strip()


def _clean_methods(value):
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    cleaned = []
    for item in items:
        name = _clean(item)
        if name and name not in cleaned:
            cleaned.append(name[:MAX_METHOD_LENGTH])
    return cleaned[:MAX_METHODS]


def _payload(merchant):
    methods = merchant.refund_methods if isinstance(merchant.refund_methods, list) else []
    return {
        "return_policy": merchant.return_policy or "",
        "refund_policy": merchant.refund_policy or "",
        "refund_details": merchant.refund_details or "",
        "refund_methods": [str(name) for name in methods if str(name).strip()],
    }


class MerchantPolicyView(APIView):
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
        return_policy = _clean(data.get("return_policy"))
        refund_policy = _clean(data.get("refund_policy"))
        refund_details = _clean(data.get("refund_details"))
        refund_methods = _clean_methods(data.get("refund_methods"))
        if not return_policy or not refund_policy:
            return Response(
                {"error": "Write both your return policy and your refund policy before continuing."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        for label, text in (("Return policy", return_policy), ("Refund policy", refund_policy), ("Refund details", refund_details)):
            if len(text) > MAX_POLICY_LENGTH:
                return Response(
                    {"error": f"{label} must be {MAX_POLICY_LENGTH} characters or fewer."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        merchant.return_policy = return_policy
        merchant.refund_policy = refund_policy
        merchant.refund_details = refund_details
        merchant.refund_methods = refund_methods
        merchant.save(update_fields=["return_policy", "refund_policy", "refund_details", "refund_methods"])
        return Response(_payload(merchant))
