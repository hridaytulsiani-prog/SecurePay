# EscroSafe Shopify thank-you block — merchant import guide

One file, five minutes. The merchant imports our block, pastes their key,
adds the webhook and pixel, then tests.

## What we send each merchant

1. The block JSON file (exported once from our dummy store).
2. Their `merchant_key` from the EscroSafe panel.
3. Our backend host, e.g. `https://api.escrosafe.com`.

## Merchant steps

### 1. Import the block

1. Open Apps, then Checkout Blocks.
2. Go to Blocks, then Create block.
3. Click Import from template, or open Dynamic content and Import block.
4. Upload our JSON file and place it on the Thank you page.

### 2. Put in their key

1. Open the imported block.
2. Find `KEY` in both button links.
3. Replace it with their own `merchant_key`.
4. Keep `HOST` as our host. Save.

### 3. Add the orders webhook

Settings > Notifications > Webhooks > Create webhook:

- Event: Order creation.
- Format: JSON.
- URL: `https://HOST/payments/v1/shopify-order-webhook/`.
- Tell us the secret so we save it against their store.

### 4. Add the pixel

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

### 5. Test

1. Place a real COD order.
2. Wait a few seconds, then click `Pay via EscroSafe Secure UPI`.
3. The buyer must land on our QR page with no form.
4. If a phone-only form shows, type the phone once and continue.

## How we make the JSON (done once by us)

1. Paste [shopify_thankyou_block_snippet.html](shopify_thankyou_block_snippet.html)
   into one Dynamic content block on our dummy store, with HOST and a test KEY.
2. Export that block from Checkout Blocks as JSON.
3. Ship the JSON to merchants with this guide.
