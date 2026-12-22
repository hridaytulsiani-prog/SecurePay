"""Delete stored Shopify `orders/create` payloads older than the retention period.

`ShopifyOrderEvent.payload` is the raw webhook body and holds customer personal
data (name, email, phone, addresses). The pay link only needs it for the first
minutes after the order, so it is kept for a fixed window (default 90 days) and
then deleted. Orders, payments, settlements and refunds are NOT touched.

Run daily from cron (see deploy/purge-shopify-events.cron):
    python manage.py purge_shopify_events            # delete older than 90 days
    python manage.py purge_shopify_events --days 60
    python manage.py purge_shopify_events --dry-run  # only count
"""
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from payments.models import ShopifyOrderEvent

DEFAULT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 7
BATCH_SIZE = 500


class Command(BaseCommand):
    help = "Delete ShopifyOrderEvent rows older than the retention period (default 90 days)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=DEFAULT_RETENTION_DAYS,
            help=f"Keep events newer than this many days (default {DEFAULT_RETENTION_DAYS}).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Only print how many rows would be deleted.",
        )

    def handle(self, *args, **options):
        days = options["days"]
        if days < MIN_RETENTION_DAYS:
            # A typo like --days 0 must not wipe the table the pay link reads from.
            raise CommandError(f"--days must be at least {MIN_RETENTION_DAYS}.")

        cutoff = timezone.now() - timedelta(days=days)
        old = ShopifyOrderEvent.objects.filter(created_at__lt=cutoff)

        if options["dry_run"]:
            self.stdout.write(
                f"Would delete {old.count()} Shopify order event(s) older than {days} days."
            )
            return

        deleted = 0
        while True:
            ids = list(old.values_list("pk", flat=True)[:BATCH_SIZE])
            if not ids:
                break
            count, _ = ShopifyOrderEvent.objects.filter(pk__in=ids).delete()
            deleted += count

        self.stdout.write(
            f"Deleted {deleted} Shopify order event(s) older than {days} days."
        )
