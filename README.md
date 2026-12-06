# eBay plugin for ZenShop

Imports paid eBay orders as ZenShop orders and tells eBay when an order ships (tracking number and carrier).
Uses the eBay REST APIs: OAuth2 user refresh-token flow and the Sell Fulfillment API (`getOrders`, `getOrder`,
`createShippingFulfillment`). Production (`api.ebay.com`) and sandbox (`api.sandbox.ebay.com`).

## Setup

1. Create an application at developer.ebay.com and note the **App ID (Client ID)** and **Cert ID (Client Secret)**.
2. Authorise your seller account for the scope `https://api.ebay.com/oauth/api_scope/sell.fulfillment` and keep the long-lived **refresh token**.
3. In the ZenShop back office open the plugin settings and fill: App ID, Cert ID, refresh token (all stored encrypted), the marketplace (`EBAY_DE`, `EBAY_FR`, `EBAY_IT`, `EBAY_ES`, `EBAY_NL`, `EBAY_AT`, `EBAY_BE`, `EBAY_IE`, `EBAY_GB`, `EBAY_CH`, `EBAY_PL`) and, for tests, the sandbox switch.
4. Every eBay SKU you sell must exist as a catalog SKU in ZenShop (product or variant SKU). The store currency must be the currency of the eBay orders.

## What it does

- **Import**: a background job (every 10 minutes) and the staff button *Import orders now* fetch orders created since the stored cursor
  (first run: last 30 days) that are not yet fulfilled. Paid, non-cancelled orders go through the core marketplace port
  (`external_order_importer_for`), source `ebay`, reference = eBay `orderId`. The core makes this idempotent, deducts stock and
  stores the order as *processing*. Unpaid, cancelled or refunded orders are skipped (and picked up later if they become paid, since the window overlaps by 10 minutes).
- **Unknown SKUs** never stop the batch: they are listed in the status page, and the cursor is held back (at most 14 days) so the order is retried once the catalog is fixed.
- **Shipment confirmation**: when an eBay order moves to *shipped*, the plugin asks the carrier plugin for tracking
  (`plugin_manager.shipment_tracking`) and calls `createShippingFulfillment`. Recorded once per order in `ebay_fulfillments`.
- State lives in the plugin-owned tables `ebay_sync_state` (cursor and last result) and `ebay_fulfillments`.

## API (staff, permission `orders:manage`)

- `GET /api/v1/plugins/ebay/status` - configuration flags and last sync result.
- `POST /api/v1/plugins/ebay/import?days=N` - import now; `days` (1-90) re-reads that window instead of continuing from the cursor.

## Not covered / limits

- **Stock sync to eBay is not implemented**: the core offers plugins no read-only stock port (only the inventory service used for order placement, which locks and deducts), so there is nothing safe to push to the Sell Inventory API.
- The core has no per-plugin scheduling beyond `get_background_jobs` (used here) and no "shipped" callback other than the `order.status_changed` event (used here). The confirmation runs inside that event, so a slow eBay call delays the status change request slightly; failures are logged and never block the order.
- Discounts, eBay taxes and multi-quantity price adjustments are not modelled: the unit price is eBay's `lineItemCost`, shipping is `pricingSummary.deliveryCost` minus `deliveryDiscount`.
- Orders in another currency than the store's are reported as failed (core rule). Cancellations or returns on eBay after import are not propagated.
- The carrier name from the carrier plugin is sent as `shippingCarrierCode` unchanged; eBay may expect its own carrier codes.
- Requests are retried (max 3) on HTTP 429/5xx with `Retry-After` or exponential backoff; one token refresh on HTTP 401.

## Unverified against the live API

This plugin was only tested with mocked HTTP transports (`httpx.MockTransport`) against the real ZenShop core import port. It has not
been run against api.ebay.com or the sandbox. Field names (`orderPaymentStatus`, `cancelStatus.cancelState`,
`fulfillmentStartInstructions[].shippingStep.shipTo`, `lineItemCost`, the `filter` syntax and the `Location` header of the fulfillment)
follow eBay's documentation as understood and may need adjustment. Test in the sandbox first.

## Tests

```
rsync -a --exclude .git --exclude .github --exclude tests --exclude __pycache__ ./ <ZenShop>/app/plugins/ebay/
cd <ZenShop> && python -m pytest -q -p tests.conftest ../ebay-plugin/tests
```

Licensed under AGPL-3.0.
