# Warmistry Operations — Direct supplier fulfillment (option B)

## Route

Airtable → Teeinblue Seller API (download links, addresses) → Teeinblue MCP
(Product Base ID, TIB Variant ID, printareas) → **staff confirms supplier
catalog mappings** → staff approves per-item file and addresses → **admin
explicitly authorizes a direct supplier order** → Printify / Printway /
Dreamship APIs → supplier tracking polling.

**Never trigger Teeinblue's Confirm & Send to fulfill for an order that will
be submitted by Warmistry Operations.** Always verify there is no prior
fulfillment attempt on Teeinblue, Shopify or the supplier before releasing.

## Different identifiers

Example Round Ceramic, supplied and cross-checked with Teeinblue:
- Shopify SKU: `4nv_1020387_9340039`
- Campaign ID: `1020387`
- Teeinblue Product Base: `377197`
- Teeinblue Variant: `9340039`
- Printway fulfilled SKU: `10017849`
- Printway fulfillment catalog: `CRORUS`
- Teeinblue printareas: `artwork_front` and `artwork_back`
- **Printway V3 API variant ID**: ***not verified yet***, must not silently
  reuse TIB Variant ID or fulfilled SKU.
- **Printway made_in_location and product_location**: ***not verified yet***,
  must come from Printway supplier API/catalog.

The new `direct_supplier_skus` table separates Shopify SKU, TIB Product
Base/Variant, fulfilled SKU, supplier Variant ID, print areas and factory
location. Entries remain **not approved** until an admin checks supplier-side
data and explicitly confirms the form. No historical order is auto-sent.

## Environment / API access

**Web Service** runs manual order releases; the following credentials must
be stored in Render Web Service environment (never chat or GitHub):
- Printify: `PRINTIFY_API_TOKEN`, `PRINTIFY_SHOP_ID`. Confirm Printify shop
  Order Approval = **Manual** before enabling live dispatch.
- Printway V3: `PRINTWAY_ACCESS_TOKEN`, `PRINTWAY_CREATE_PATH`,
  `PRINTWAY_DETAIL_PATH`. Confirm the exact V3 order endpoints against
  the vendor API docs for the account before enabling. Printway create
  may trigger auto-charge depending on account settings.
- Dreamship: `DREAMSHIP_API_KEY` (test orders are flagged `test_order=true`).

**Cron Job** needs the relevant read credentials for tracking polling.
Existing Teeinblue API tokens belong to Cron separately; API connections
inside Teeinblue do not transfer credentials to Warmistry Operations.

Only direct provider API tokens are used for provider submissions. Teeinblue
MCP and Seller API are **read-only**, never used to send orders.

## Safety gates

1. `PROVIDER_TEST_MODE=true` — always deny direct Printify and Printway
   creation; Dreamship can create a non-billed, non-fulfilled test order only
   after an admin explicitly clicks the send form.
2. `ENABLE_LIVE_DISPATCH=false` — independent kill switch; setting test
   mode false alone does not enable real production.
3. `PRINTIFY_MANUAL_APPROVAL_CONFIRMED=false` — must only be set true once
   Printify store settings are checked and Order Approval is Manual.
4. Per-order preflight checks paid/not cancelled/UNFULFILLED order, shipping
   completeness, reviewed item signature, correct linked printarea
   artwork, confirmed supplier mapping, and prior jobs.
5. Admin enters `DIRECT SEND` and checks manual confirmation that the
   order has not already gone to Teeinblue / Shopify / supplier.
6. After a supplier POST is started, ambiguous errors are **not retried**.
   The record stays `uncertain` until reconciled by provider order ID.
7. No webhook or Cron automatically dispatches orders. Tracking-only
   polling is allowed for submitted orders; Shopify tracking writes remain off.

**Before pilot:** Set up read-only supplier access, verify all supplier
catalog/variant data, confirm destination account and auto-approval settings,
then conduct a safe dry run / Dreamship test with a sample order.
Only change production switches after a separate explicit authorization
to incur fees, and never on historical orders without checking their status.
