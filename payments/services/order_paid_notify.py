"""After a successful payment, tell the buyer and the merchant.

Sends a receipt to the buyer, a "new order" mail to the merchant and adds a
"New order received" entry to the merchant dashboard. Each one is recorded as
a PaymentNotification with its own dedupe key, so repeat callbacks never send
a second copy.
"""
import logging
import threading
from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.mail import send_mail
from django.db import connection
from django.utils import timezone

from payments.models import PaymentNotification


logger = logging.getLogger(__name__)


def _record(order, key, event_type, channel, title, message):
    return PaymentNotification.objects.get_or_create(
        dedupe_key=f"{channel}:{key}:{order.id}",
        defaults={
            "merchant": order.merchant,
            "order": order,
            "event_type": event_type,
            "channel": channel,
            "title": title,
            "message": message,
            "status": PaymentNotification.STATUS_PENDING,
        },
    )


def _mark(notification, status):
    notification.status = status
    notification.sent_at = timezone.now() if status == PaymentNotification.STATUS_SENT else None
    notification.save(update_fields=["status", "sent_at"])


def _email(order, key, recipient, subject, body):
    notification, created = _record(order, key, key, PaymentNotification.CHANNEL_EMAIL, subject, body)
    if not created:
        return
    sender = formataddr(("EscroSafe", parseaddr(settings.DEFAULT_FROM_EMAIL)[1]))
    try:
        send_mail(subject, body, sender, [recipient])
    except Exception:
        logger.exception("[order-paid] %s email failed for order %s", key, order.merchant_order_id)
        _mark(notification, PaymentNotification.STATUS_FAILED)
        return
    _mark(notification, PaymentNotification.STATUS_SENT)


def send_order_paid_notifications(order, customer_email=""):
    """Create the dashboard entry and send both emails for a paid order."""
    customer = order.customer_info
    name = (customer.customer_name if customer else "") or "there"
    reference = order.merchant_order_id
    amount = f"{order.order_currency or 'INR'} {order.order_amount:.2f}"
    merchant = order.merchant

    dashboard, created = _record(
        order, "new_order", "new_order", PaymentNotification.CHANNEL_DASHBOARD,
        "New order received", f"Order {reference} for {amount} is paid.",
    )
    if created:
        _mark(dashboard, PaymentNotification.STATUS_SENT)

    recipient = str(customer_email or (customer.customer_email if customer else "")).strip()
    if recipient:
        _email(
            order, "customer_payment_success", recipient,
            f"Payment successful - order {reference}",
            f"Hi {name},\n\nWe received your payment of {amount} for order {reference} "
            f"from {merchant.merchant_name}.\n\nThank you,\nEscroSafe",
        )
    else:
        logger.warning("[order-paid] no buyer email for order %s", reference)

    if merchant.merchant_email:
        _email(
            order, "merchant_new_order", merchant.merchant_email,
            f"New order received - {reference}",
            f"Hi {merchant.merchant_name},\n\nYou have a new paid order.\n\n"
            f"Order: {reference}\nAmount: {amount}\nCustomer: {name}\n\n"
            "See it in your EscroSafe dashboard.\n\nEscroSafe",
        )


def _run(order, customer_email):
    try:
        send_order_paid_notifications(order, customer_email)
    except Exception:
        logger.exception("[order-paid] notifications failed for order %s", order.merchant_order_id)
    finally:
        connection.close()


def notify_order_placed(order, session=None):
    """Send in the background so the payment reply is not held up by email."""
    snapshot = (session.customer_snapshot if session else None) or {}
    threading.Thread(target=_run, args=(order, snapshot.get("email", "")), daemon=True).start()
