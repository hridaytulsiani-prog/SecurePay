import time

from django.core.management.base import BaseCommand
from django.utils import timezone

from payments.models import OrderInfo, SettlementRecord
from payments.services.settlement_release import process_due_releases, refresh_release_eligibility


class Command(BaseCommand):
    help = (
        "TAT scanner: recompute delivery + 12h eligibility for held orders, "
        "then fire the Omniware split call for every due order with no "
        "return/cancel flag. Single run by default; --loop keeps it scanning "
        "every --interval-hours inside this process (code-level scheduler)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--provider", default=None)
        parser.add_argument("--merchant-id", default=None, type=int)
        parser.add_argument(
            "--loop",
            action="store_true",
            help="Run forever, scanning every --interval-hours (default 4).",
        )
        parser.add_argument(
            "--interval-hours",
            default=4,
            type=float,
            help="Hours between scans in --loop mode.",
        )

    def _scan(self, options):
        held = OrderInfo.objects.select_related("shipment_id").filter(payment_state="FUNDS_HELD")
        if options.get("merchant_id") is not None:
            held = held.filter(merchant_id=options["merchant_id"])
        refreshed = 0
        for order in held.iterator():
            if options.get("provider") and (order.payment_provider or "") != options["provider"]:
                continue
            try:
                refresh_release_eligibility(order)
            except Exception as exc:
                self.stderr.write(f"Skipping {order.merchant_order_id}: refresh failed: {exc}")
                continue
            refreshed += 1
        results = process_due_releases(options.get("provider"), options.get("merchant_id"))
        split = sum(
            1
            for record in results
            if isinstance(getattr(record, "raw_response", None), dict)
            and record.raw_response.get("split_sent")
            and record.status == SettlementRecord.STATUS_PROCESSING
        )
        return refreshed, split

    def handle(self, *args, **options):
        if not options.get("loop"):
            refreshed, split = self._scan(options)
            self.stdout.write(
                self.style.SUCCESS(f"Refreshed {refreshed} held orders, split {split} due orders.")
            )
            return
        interval = max(float(options.get("interval_hours") or 4), 0.05)
        self.stdout.write(
            self.style.SUCCESS(
                f"TAT scanner looping every {interval}h. Stop with Ctrl+C."
            )
        )
        while True:
            stamp = timezone.now().isoformat()
            try:
                refreshed, split = self._scan(options)
            except Exception as exc:  # keep scanning even if one cycle fails
                self.stderr.write(f"[{stamp}] TAT scan failed: {exc}")
            else:
                self.stdout.write(
                    f"[{stamp}] Refreshed {refreshed} held orders, split {split} due orders."
                )
            try:
                time.sleep(interval * 3600)
            except KeyboardInterrupt:
                self.stdout.write("TAT scanner stopped.")
                return
