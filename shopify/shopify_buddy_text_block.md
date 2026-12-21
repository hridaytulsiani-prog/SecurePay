# EscroSafe button for Checkout Buddy (Thank you page Text block)

Checkout Buddy does NOT run Shopify Liquid. It uses its own variables:
`{{ firstName }}`, `{{ orderNumber }}`, `{{ toMoney(orderTotal) }}`.
Paste the block below, not the Liquid snippet. Links use markdown.

## Heading box

```
Thank you, {{ firstName }}!
```

## Text box

```
Your cash total is {{ toMoney(orderTotal) }} with the COD fee.

[Pay via EscroSafe Secure UPI](https://HOST/payments/v1/shopify-start/?merchant_key=KEY&order_id={{ orderNumber }}&amount={{ toMoney(orderTotal) }}&waive_fee=true)

Pay online now and the COD fee is removed at payment. Prepaid orders ship
first. EscroSafe protects your money till delivery.
```

Replace HOST with the backend host and KEY with the merchant key.
Keep everything in ONE Text block.

## Why waive_fee=true

The button sends the full total so the backend always finds the order.
The backend then cuts the shipping fee itself and the QR charges the
smaller prepaid amount. No Liquid math is needed in the app.

## Buddy settings for this block

- Where it shows: Thank you page, top position.
- Who sees it: Only orders that match conditions, payment method is
  Cash on Delivery (so prepaid orders never see it).
- After saving in Buddy: open Shopify's checkout editor, open the Thank
  you page, add the app block under Checkout Buddy, and turn it on.
