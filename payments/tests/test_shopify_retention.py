from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from payments.models import ShopifyOrderEvent


def _event(age_days):
    event = ShopifyOrderEvent.objects.create(
        topic="orders/create", shop_domain="demo.myshopify.com", payload={"id": 1}
    )
    # created_at is auto_now_add, so backdate it with an update.
    ShopifyOrderEvent.objects.filter(pk=event.pk).update(
        created_at=timezone.now() - timedelta(days=age_days)
    )
    return event.pk


class PurgeShopifyEventsTests(TestCase):
    def run_cmd(self, *args):
        out = StringIO()
        call_command("purge_shopify_events", *args, stdout=out)
        return out.getvalue()

    def test_deletes_only_events_older_than_retention(self):
        old = _event(91)
        recent = _event(89)
        self.run_cmd()
        remaining = set(ShopifyOrderEvent.objects.values_list("pk", flat=True))
        self.assertNotIn(old, remaining)
        self.assertIn(recent, remaining)

    def test_dry_run_deletes_nothing(self):
        _event(200)
        output = self.run_cmd("--dry-run")
        self.assertIn("Would delete 1", output)
        self.assertEqual(ShopifyOrderEvent.objects.count(), 1)

    def test_custom_days(self):
        _event(40)
        self.run_cmd("--days", "30")
        self.assertEqual(ShopifyOrderEvent.objects.count(), 0)

    def test_tiny_retention_is_refused(self):
        _event(5)
        with self.assertRaises(CommandError):
            self.run_cmd("--days", "0")
        self.assertEqual(ShopifyOrderEvent.objects.count(), 1)
