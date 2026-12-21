# Connect a Shopify store to EscroSafe (manual payment method)

This is the merchant-facing instruction set. Every new Shopify merchant
follows the same 5 steps. Steps 1-2 happen in the EscroSafe panel,
steps 3-5 in their Shopify admin.

## What we give the merchant

1. Their `merchant_key` (EscroSafe panel > HELP / API keys).
2. Our backend host, e.g. `https://api.escrosafe.com`.
3. Our checkout page URL, e.g. `https://merchant.escrosafe.com/checkout`.
4. The webhook secret shown when they create the `orders/create` webhook.

## Step 1 - Create the manual payment method

Shopify admin > Settings > Payments > Manual payment methods >
Create custom payment method.

- Name: `Pay with EscroSafe` (this exact word matters, the Thank You
  button only shows for this gateway).
- Additional details: `Secure UPI / card payment via EscroSafe`.
- Payment instructions shown at checkout:
  `Place the order, then click "Pay with EscroSafe" on the next page
  to complete your payment.`
- Activate it.

## Step 2 - Add the Pay button to the Thank You page

Stores that still have it: Settings > Checkout > Additional scripts
(Order status page). New stores: Settings > Checkout > Customize >
Thank you page, add a custom code block. Paste this, with HOST and
KEY replaced:

```
{% if order.gateway contains 'EscroSafe' %}
<a href="https://HOST/payments/v1/shopify-start/?merchant_key=KEY&order_id={{ order.name | url_encode }}&amount={{ order.total_price | money_without_currency | remove: ',' | strip }}&currency={{ order.currency }}"
   style="display:block;text-align:center;background:#173d38;color:#fff;
          padding:14px;border-radius:8px;font-size:16px;text-decoration:none;">
  Pay with EscroSafe
</a>
{% endif %}
```

The `{% if %}` guard hides the button for COD and other methods.
Keep the same button on the Order Status page as backup.

## Step 3 - Add the Customer Events pixel (required)

Settings > Customer events > Add custom pixel, trigger
`checkout_completed`:

```
fetch('https://HOST/payments/v1/shopify-pixel-collect/', {
  method: 'POST',
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({
    order_id: String(event.data.checkout.order.id || ''),
    order_name: event.data.checkout.order.name || '',
    amount: event.data.checkout.totalPrice.amount || '',
    currency: event.data.checkout.totalPrice.currencyCode || ''
  })
});
```

Without this, orders whose button URL carries only the amount cannot
be matched to an order number.

## Step 4 - Add the orders webhook (required)

Settings > Notifications > Webhooks > Create webhook:

- Event: Order creation (`orders/create`)
- Format: JSON
- URL: `https://HOST/payments/v1/shopify-order-webhook/`
- Secret: paste the secret from our panel into
  `SHOPIFY_ORDER_WEBHOOK_SECRET` on our side.

This delivers phone and address, which Thank You page code cannot see.

## Step 5 - Test before going live

1. Create a manual test order or place a real order with
   Pay with EscroSafe.
2. On the Thank You page, click Pay with EscroSafe.
3. The buyer must land on our checkout (`/checkout?session_id=...`).
4. If phone or address is missing, a short form asks for it -
   that is expected, fill it and continue to the QR.

## Troubleshooting for merchants

- Button missing: the manual method name must contain `EscroSafe`.
- Button shows for COD orders: the `{% if order.gateway %}` guard
  was deleted, paste it back.
- `order id, amount, and customer phone are required`: pixel or
  webhook is not installed, or the buyer skipped the phone form.
- Wrong amount: never round the Liquid amount, pass it through
  exactly as `money_without_currency`.
