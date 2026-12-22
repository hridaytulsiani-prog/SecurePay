#!/bin/bash
# Daily retention job (Shopify order payloads older than 90 days).
cd /home/admin/SecurePay || exit 1
set -a
. /home/admin/.env
set +a
/home/admin/venv/bin/python manage.py purge_shopify_events
