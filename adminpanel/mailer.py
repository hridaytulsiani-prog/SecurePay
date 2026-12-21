"""Send an email the same way order confirmations are sent: Django SMTP (EMAIL_* settings),
from DEFAULT_FROM_EMAIL shown as "EscroSafe". Raises on failure so callers can show an error."""

from email.utils import formataddr, parseaddr

from django.conf import settings
from django.core.mail import EmailMessage


def send_email(to_email, subject, text_body, attachments=None):
    """attachments: list of (filename, text_content, mime_type)."""
    sender = formataddr(("EscroSafe", parseaddr(settings.DEFAULT_FROM_EMAIL)[1]))
    email = EmailMessage(subject=subject, body=text_body, from_email=sender, to=[to_email])
    for name, content, mime in attachments or []:
        email.attach(name, content, mime)
    email.send(fail_silently=False)
