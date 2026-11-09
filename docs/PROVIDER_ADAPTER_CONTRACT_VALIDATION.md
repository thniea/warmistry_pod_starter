# Warmistry POD - Provider Adapter Contract Validation

This stage adds offline adapter contract reviews for Printify, Dreamship and
Printway. It is NOT a live provider integration and it cannot create orders.

## Use

Sign in as Django staff and visit:

    http://127.0.0.1:8000/routing/adapter-preview/

Or from the directory containing manage.py:

    python manage.py preview_provider_contracts --order DEMO-ROUTE-001

Optional safe JSON export:

    python manage.py preview_provider_contracts --output .local-reports/provider_contracts.json

If DEMO-ROUTE-001 is not present, run python manage.py demo_full_flow
(without --run) to create synthetic data.

## Provider status

Printify: The official reference at https://developers.printify.com/
describes order external_id, line_items, address_to and blueprint-based
print_provider_id, blueprint_id, variant_id and print_areas. This
preview checks numeric IDs but intentionally omits artwork, shop_id,
shipping_method and shipping recipient.

Dreamship: The official reference at
https://docs.dreamship.com/reference/createorder describes address,
line_items, reference_id and test_order. Item variant and print area
details are placeholders pending verification for the merchant's catalog.

Printway: Official v3 migration notice:
https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system
No verified merchant Order Create request schema is available in this
project. Its adapter therefore emits INTERNAL fields only and does
not fabricate a production API request format.

## Safety and lifecycle

- ProductionDispatchDisabled unconditionally blocks create, cancel and
  Shopify fulfillment updates, including if environment flags are set.
- Adapter previews are deterministic; DRYRUN hashes are NOT remote provider
  idempotency guarantees.
- Live send is never enabled, including after all local mapping fields pass.
- No actual customer name, email, address, artwork file URL, tracking
  number, API token or real order ID is included.
- No database schema changes, no new migrations.
- Tests use synthetic DEMO-ROUTE-001 and mocks; never #WIT1099.

## Missing for a production deployment

Provider contract confirmation per merchant and product; Printify shop_id;
full Dreamship line_items and Printway schema; print-ready artwork checks;
shipping/address authorization; Teeinblue source-order cancellation proof;
real idempotency plus timeout reconciliation and retry rules; credentials
and allowed permissions; safe webhook signature verification, carrier
tracking and email permissions; operator UAT and an explicit approval gate.
