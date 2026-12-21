from types import SimpleNamespace
from unittest.mock import patch

import requests
from django.test import SimpleTestCase, override_settings

from payments.services import shopify_flow


def _session(title="shopify", merchant_key="mk", order_id="#1001"):
    return SimpleNamespace(
        page_snapshot={"title": title},
        merchant_key=merchant_key,
        order_snapshot={"order_id": order_id},
    )


class _InlineThread:
    def __init__(self, target, args, daemon):
        self.run = lambda: target(*args)

    def start(self):
        self.run()


@override_settings(
    SHOPIFY_FLOW_WEBHOOK_URL="https://flow.example/hook",
    SHOPIFY_FLOW_WEBHOOK_TOKEN="token",
    SHOPIFY_FLOW_MERCHANT_KEY="mk",
)
@patch.object(shopify_flow.threading, "Thread", _InlineThread)
@patch.object(shopify_flow.time, "sleep")
@patch.object(shopify_flow.requests, "post")
class ShopifyFlowTests(SimpleTestCase):
    def test_sends_order_number_with_token(self, post, _sleep):
        shopify_flow.notify_order_paid(_session(order_id="1001"))
        post.assert_called_once_with(
            "https://flow.example/hook",
            json={"orderNumber": "#1001"},
            headers={"X-Api-Key": "token"},
            timeout=10,
        )

    def test_skips_other_platforms_and_other_merchants(self, post, _sleep):
        shopify_flow.notify_order_paid(None)
        shopify_flow.notify_order_paid(_session(title="wix"))
        shopify_flow.notify_order_paid(_session(merchant_key="someone-else"))
        post.assert_not_called()

    def test_retries_then_gives_up_without_raising(self, post, _sleep):
        post.side_effect = requests.ConnectionError()
        shopify_flow.notify_order_paid(_session())
        self.assertEqual(post.call_count, 3)
