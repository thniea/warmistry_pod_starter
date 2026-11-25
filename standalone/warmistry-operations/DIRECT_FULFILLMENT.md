# Warmistry Operations — Direct supplier fulfillment (option B)

## Route

Shopify orders arrive through the configured Shopify or Airtable importer. Teeinblue
supplies design files and Product Base evidence. An admin approves the supplier
mapping. A staff member or admin checks the address and designs and confirms each
supplier submission. Printway and Dreamship return order status and tracking to
Warmistry Operations.

**Never trigger Teeinblue's Confirm & Send to fulfill for an order that will
be submitted by Warmistry Operations.** Always verify there is no prior
fulfillment attempt on Teeinblue, Shopify or the supplier before releasing.

## Different identifiers

Example Round Ceramic, supplied and cross-checked with Teeinblue:
- Shopify SKU: `4nv_1020387_9340039`
- Campaign ID: `1020387`
- Teeinblue Product Base: `377197`
- Teeinblue Variant: `9340039`
- Teeinblue Fulfilled SKU and Printway API variant ID: `10017849`
- Printway SKU: `PW-CRORUS-CIRCLE-TWO SIDES`
- Printway catalog: `CRORUS`
- Teeinblue print areas: `artwork_front` and `artwork_back`, each 898 × 898 px at 300 DPI
- Printway V3 accepts `quantity` in create requests. Send the verified manufacturing
  country for a country-specific product and include `product_location` when the
  supplier specifies a factory. Keep the mapping pending until the artwork
  layout for the specific variant is verified.

The new `direct_supplier_skus` table separates Shopify SKU, TIB Product
Base/Variant, fulfilled SKU, supplier Variant ID, print areas and factory
location. Entries remain **not approved** until an admin checks supplier-side
data and explicitly confirms the form. No historical order is auto-sent.

## Environment / API access

**Web Service** runs manual order releases; the following credentials must
be stored in Render Web Service environment (never chat or GitHub):
- Printway V3: `PRINTWAY_ACCESS_TOKEN`, `PRINTWAY_CREATE_PATH`,
  `PRINTWAY_DETAIL_PATH`. Confirm the exact V3 order endpoints against
  the vendor API docs for the account before enabling. Printway create
  may trigger auto-charge depending on account settings.
- Dreamship: `DREAMSHIP_API_KEY` (test orders are flagged `test_order=true`).

**Cron Job** polls suppliers for which it has read credentials. After each
scheduled run the web service polls the other suppliers using its own configured
credentials. Both paths perform read-only supplier order lookups.
Existing Teeinblue API tokens belong to Cron separately; API connections
inside Teeinblue do not transfer credentials to Warmistry Operations.

Only direct provider API tokens are used for provider submissions. Teeinblue
MCP and Seller API are **read-only**, never used to send orders.

## Safety gates

1. `PROVIDER_TEST_MODE=true` — always deny direct Printway
   creation; Dreamship can create a non-billed, non-fulfilled test order only
   after a staff member or admin explicitly clicks the send form.
2. `ENABLE_LIVE_DISPATCH=false` — independent kill switch; setting test
   mode false alone does not enable real production.
3. Per-order preflight checks paid/not cancelled/UNFULFILLED order, shipping
   completeness, reviewed item signature, correct linked printarea
   artwork, confirmed supplier mapping, and prior jobs.
4. A staff member or admin checks that the order has not already been sent in Teeinblue,
   Shopify or the supplier portal, clicks the send button and confirms the supplier in the dialog.
5. After a supplier POST is started, ambiguous errors are **not retried**.
   The record stays `uncertain` until reconciled by provider order ID.
6. No webhook or Cron automatically dispatches orders. Tracking-only
   polling is allowed for submitted orders; Shopify tracking writes remain off.

**Before pilot:** Set up read-only supplier access, verify all supplier
catalog/variant data, confirm destination account and auto-approval settings,
then conduct a safe dry run / Dreamship test with a sample order.
Only change production switches after a separate explicit authorization
to incur fees, and never on historical orders without checking their status.
