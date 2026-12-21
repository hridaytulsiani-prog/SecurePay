from django.db import models
from django.utils import timezone


class ReturnShipment(models.Model):
    """A reverse-logistics leg for one order (customer -> merchant).

    Kept separate from the forward Shipment so return scans never touch the
    delivery record. The merchant dashboard "Returned orders" tab, the verify
    step and the pickup/delivered recording scripts all read this row.
    """

    STATUS_CREATED = "created"
    STATUS_PICKUP_SCHEDULED = "pickup_scheduled"
    STATUS_IN_TRANSIT = "in_transit"
    STATUS_DELIVERED = "delivered"
    STATUS_CANCELLED = "cancelled"

    STATUS_CHOICES = [
        (STATUS_CREATED, "Created"),
        (STATUS_PICKUP_SCHEDULED, "Pickup scheduled"),
        (STATUS_IN_TRANSIT, "In transit"),
        (STATUS_DELIVERED, "Delivered"),
        (STATUS_CANCELLED, "Cancelled"),
    ]

    order = models.ForeignKey(
        "payments.OrderInfo",
        on_delete=models.CASCADE,
        related_name="return_shipments",
    )
    awb = models.CharField(max_length=64, blank=True, default="")
    courier = models.CharField(max_length=128, blank=True, default="")
    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default=STATUS_CREATED)
    pickup_date = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    history = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def add_history(self, status, note=None):
        entry = {"ts": timezone.now().isoformat(), "status": status}
        if note:
            entry["note"] = note
        history = list(self.history or [])
        history.append(entry)
        self.history = history
        self.save(update_fields=["history", "updated_at"])
        return entry

    def __str__(self):
        return f"ReturnShipment {self.id} order={self.order_id} awb={self.awb or '-'} status={self.status}"
