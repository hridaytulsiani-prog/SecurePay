"""Remove localhost dummy payment data, keep every real transaction.

Deletes (default dry-run, pass --confirm to execute):
  * Orders paid/marked through the dummy path: every payment attempt on
    them is provider "mock_omniware" (demo-complete and mock QR runs),
    including DEMO* transaction ids.
  * Their attempts, events, state transitions, ledger entries, settlement
    records and notifications (order delete cascades most of these;
    events are SET_NULL so they are removed explicitly).
  * Orphan payment events left behind by earlier deletes.
  * Explicit test-mode checkout sessions and sessions that point at a
    deleted order.

Never touched: merchants, customers, shipments, enquiries, and any order
with a real-provider attempt (omniware/phonepe/...), even a failed one.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from payments.models import CheckoutSession, OrderInfo, PaymentAttempt, PaymentEvent


TEST_MODE_KEY = "_escrosafe_test_mode"


def _dummy_orders():
    """Orders whose whole payment trail is dummy (mock provider only)."""
    dummy_ids = []
    for order in OrderInfo.objects.prefetch_related("payment_attempts").all():
        attempts = list(order.payment_attempts.all())
        if not attempts:
            continue
        if all(attempt.provider == "mock_omniware" for attempt in attempts):
            dummy_ids.append(order.pk)
    return OrderInfo.objects.filter(pk__in=dummy_ids)


class Command(BaseCommand):
    help = "Delete localhost dummy (mock_omniware) payment data. Dry-run unless --confirm."

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirm",
            action="store_true",
            help="Actually delete. Without it, only counts are printed.",
        )

    def handle(self, *args, **options):
        confirm = options["confirm"]
        orders = _dummy_orders()
        order_ids = list(orders.values_list("pk", flat=True))
        merchant_order_ids = set(
            orders.values_list("merchant_order_id", flat=True)
        )
        events = PaymentEvent.objects.filter(order_id__in=order_ids)
        orphan_events = PaymentEvent.objects.filter(order__isnull=True)
        test_sessions = CheckoutSession.objects.filter(
            order_snapshot__has_key=TEST_MODE_KEY
        )
        dead_sessions = CheckoutSession.objects.none()
        if merchant_order_ids:
            dead_sessions = CheckoutSession.objects.exclude(
                pk__in=test_sessions.values("pk")
            )
            matched = [s.pk for s in dead_sessions if (s.order_snapshot or {}).get("order_id") in merchant_order_ids]
            dead_sessions = CheckoutSession.objects.filter(pk__in=matched)

        report = {
            "dummy orders": len(order_ids),
            "payment events on dummy orders": events.count(),
            "orphan payment events": orphan_events.count(),
            "test-mode checkout sessions": test_sessions.count(),
            "sessions of deleted orders": dead_sessions.count(),
        }
        for label, count in report.items():
            self.stdout.write(f"{label}: {count}")
        if merchant_order_ids:
            self.stdout.write(
                "order ids: " + ", ".join(sorted(str(v) for v in merchant_order_ids)[:20])
            )
        if not confirm:
            self.stdout.write("Dry run only. Re-run with --confirm to delete.")
            return

        with transaction.atomic():
            events.delete()
            orphan_events.delete()
            test_sessions.delete()
            dead_sessions.delete()
            orders.delete()
        self.stdout.write(self.style.SUCCESS("Dummy localhost data deleted."))
