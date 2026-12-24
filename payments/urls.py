# payments/urls.py
# Mounted at /payments/ in securepay/urls.py. Merchant-facing endpoints below
# (create_payment/verify_payment/shipments) are authenticated with a merchant
# session token (see payments.auth), not Django's session/user auth.
from django.urls import path
from payments.api.v1.generate_order import (
    GenerateOrder,
    VerifyPayment,
    CreatePayment,
    CreateManualOrder,
    ShipmentListView,
    SavedShipmentTrackingView,
    MerchantNotificationListView,
    MerchantForwardedCustomerIssueListView,
    MerchantForwardedCustomerIssueMessageView,
    MerchantReturnVerifyView,
    MerchantOrderCustomerMailsView,
    MerchantOrderDeleteView,
)
from payments.api.v1.phonepe import PhonePeCallbackView, PhonePeInitiateView, PhonePeReturnView
from payments.api.v1.payment_lifecycle import PaymentWebhookView, SettlementRunView
from payments.api.v1.refunds import RefundRequestView, RefundWebhookView
from payments.api.v1.checkout_sessions import CheckoutSessionDetailView, CheckoutSessionTestOutcomeView, CheckoutSessionView
from payments.api.v1.button_config import ButtonConfigView
from payments.api.v1.shopify_start import ShopifyStartView
from payments.api.v1.shopify_app import ShopifyAppOrderView, ShopifyAppPayView, ShopifyAppStoreView, ShopifyAppWatchView
from payments.api.v1.gokwik_cart import GoKwikCartWebhookView
from payments.api.v1.storehippo_start import StoreHippoStartView
from payments.api.v1.storehippo_order import StoreHippoOrderWebhookView
from payments.api.v1.wix_start import WixStartView
from payments.api.v1.wix_order import WixOrderWebhookView
from payments.api.v1.shopify_pixel import ShopifyPixelCollectView
from payments.api.v1.shopify_order import ShopifyOrderWebhookView
from payments.api.v1.omniware import (
    CheckoutSessionDemoCompleteView,
    CheckoutSessionPaymentIntentView,
    CheckoutSessionPaymentStatusView,
    CheckoutSessionPaymentView,
    MockOmniwarePaymentView,
    OmniwarePaymentCallbackView,
)

urlpatterns = [
    path('create_payment/', CreatePayment.as_view(), name='create_payment'),
    path('verify_payment/', VerifyPayment.as_view(), name='verify_payment'),
    path('v1/shipments/', ShipmentListView.as_view(), name='shipment-list'),
    path('v1/shipments/<str:awb>/tracking/', SavedShipmentTrackingView.as_view(), name='saved-shipment-tracking'),
    path('v1/notifications/', MerchantNotificationListView.as_view(), name='merchant-notifications'),
    path('v1/customer-issues/', MerchantForwardedCustomerIssueListView.as_view(), name='merchant-forwarded-customer-issues'),
    path('v1/customer-issues/<int:issue_id>/messages/', MerchantForwardedCustomerIssueMessageView.as_view(), name='merchant-forwarded-customer-issue-messages'),
    path('v1/customer-issues/<int:issue_id>/verify-return/', MerchantReturnVerifyView.as_view(), name='merchant-return-verify'),
    path('v1/orders/<str:order_key>/customer-mails/', MerchantOrderCustomerMailsView.as_view(), name='merchant-order-customer-mails'),
    path('v1/orders/<str:order_key>/delete/', MerchantOrderDeleteView.as_view(), name='merchant-order-delete'),
    path('v1/orders/create/', CreateManualOrder.as_view(), name='manual-order-create'),
    path("v1/checkout-sessions/", CheckoutSessionView.as_view(), name="checkout-session-create"),
    path("v1/checkout-sessions/<str:session_id>/", CheckoutSessionDetailView.as_view(), name="checkout-session-detail"),
    path("v1/checkout-sessions/<str:session_id>/test-outcome/", CheckoutSessionTestOutcomeView.as_view(), name="checkout-session-test-outcome"),
    path("v1/checkout-sessions/<str:session_id>/payment/", CheckoutSessionPaymentView.as_view(), name="checkout-session-payment"),
    path("v1/checkout-sessions/<str:session_id>/payment-intent/", CheckoutSessionPaymentIntentView.as_view(), name="checkout-session-payment-intent"),
    path("v1/checkout-sessions/<str:session_id>/payment-status/", CheckoutSessionPaymentStatusView.as_view(), name="checkout-session-payment-status"),
    path("v1/checkout-sessions/<str:session_id>/demo-complete/", CheckoutSessionDemoCompleteView.as_view(), name="checkout-session-demo-complete"),
    path("v1/button-config/", ButtonConfigView.as_view(), name="button-config"),
    path("v1/shopify-start/", ShopifyStartView.as_view(), name="shopify-start"),
    path("v1/shopify-app/store/", ShopifyAppStoreView.as_view(), name="shopify-app-store"),
    path("v1/shopify-app/order/", ShopifyAppOrderView.as_view(), name="shopify-app-order"),
    path("v1/shopify-app/pay/", ShopifyAppPayView.as_view(), name="shopify-app-pay"),
    path("v1/shopify-app/watch/", ShopifyAppWatchView.as_view(), name="shopify-app-watch"),
    path("v1/gokwik-cart-webhook/", GoKwikCartWebhookView.as_view(), name="gokwik-cart-webhook"),
    path("v1/storehippo-start/", StoreHippoStartView.as_view(), name="storehippo-start"),
    path("v1/storehippo-order-webhook/", StoreHippoOrderWebhookView.as_view(), name="storehippo-order-webhook"),
    path("v1/wix-start/", WixStartView.as_view(), name="wix-start"),
    path("v1/wix-order-webhook/", WixOrderWebhookView.as_view(), name="wix-order-webhook"),
    path("v1/shopify-pixel-collect/", ShopifyPixelCollectView.as_view(), name="shopify-pixel-collect"),
    path("v1/shopify-order-webhook/", ShopifyOrderWebhookView.as_view(), name="shopify-order-webhook"),
    path("phonepe/initiate/", PhonePeInitiateView.as_view(), name="phonepe-initiate"),
    path("phonepe/return/", PhonePeReturnView.as_view(), name="phonepe-return"),
    path("phonepe/callback/", PhonePeCallbackView.as_view(), name="phonepe-callback"),
    path("webhooks/<str:provider>/", PaymentWebhookView.as_view(), name="payment-webhook"),
    path("webhooks/omniware/payment/", OmniwarePaymentCallbackView.as_view(), name="omniware-payment-callback"),
    path("mock-omniware/pay/<str:provider_uuid>/", MockOmniwarePaymentView.as_view(), name="mock-omniware-payment"),
    path("v1/refunds/", RefundRequestView.as_view(), name="refund-request"),
    path("webhooks/<str:provider>/refunds/", RefundWebhookView.as_view(), name="refund-webhook"),
    path("v1/settlements/run/", SettlementRunView.as_view(), name="settlement-run"),
]
