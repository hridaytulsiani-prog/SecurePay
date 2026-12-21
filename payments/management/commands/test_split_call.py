"""Probe the Omniware split API for one order WITHOUT changing anything.

Builds the exact payload the timer would send, calls split_transaction once,
and prints the request form plus the gateway answer. No state transition, no
record save -- safe to run any number of times to see whether the split API
itself accepts the payload.
"""
import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from payments.adapters.omniware import split_transaction
from payments.models import OrderInfo
from payments.services.settlement_release import _split_payload, resolve_split_route


class Command(BaseCommand):
    help = "Test the split API call for one order (read-only, changes nothing)."

    def add_arguments(self, parser):
        parser.add_argument("--order", required=True, help="Merchant order id, e.g. TAT-TEST-1")

    def handle(self, *args, **options):
        order = (
            OrderInfo.objects.select_related("shipment_id")
            .filter(merchant_order_id=options["order"])
            .first()
        )
        if order is None:
            raise CommandError(f"No order found with id {options['order']}")
        try:
            record = order.settlement_record
        except Exception:
            record = None
        self.stdout.write(f"mode={'MOCK' if getattr(settings, 'OMNIWARE_SPLIT_MOCK', False) else 'LIVE'}")
        self.stdout.write(f"endpoint={getattr(settings, 'OMNIWARE_SPLIT_ENDPOINT', '')}")
        route, route_attempt = resolve_split_route(order)
        if route == "unknown":
            raise CommandError("No successful payment found for split.")
        if route == "dummy":
            self.stdout.write(
                f"SIMULATED split for test payment via {route_attempt.provider} "
                f"(txn {route_attempt.provider_transaction_id or '-'}): "
                "the gateway was not called."
            )
            self.stdout.write(self.style.SUCCESS("Dummy order: split message shown, gateway untouched."))
            return
        try:
            payload = _split_payload(order, record)
        except ValueError as exc:
            raise CommandError(f"Cannot build split payload: {exc}")
        self.stdout.write(f"payload={json.dumps(payload, indent=2)}")
        try:
            form, response = split_transaction(payload)
        except Exception as exc:
            raise CommandError(f"Split call failed: {exc}")
        shown = dict(form)
        if shown.get("hash"):
            shown["hash"] = str(shown["hash"])[:16] + "..."
        self.stdout.write(f"form={json.dumps(shown, indent=2)}")
        self.stdout.write(f"response={json.dumps(response, indent=2)[:2000]}")
        self.stdout.write(self.style.SUCCESS("Split API accepted the payload."))
