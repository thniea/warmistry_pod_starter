# Teeinblue Product Base → Warmistry POD: ORIGINAL / OVERRIDE

## Business flow

Shopify creates the order; Teeinblue builds the customer-personalized artwork
and stores a Product Base pre-assigned printer. Warmistry uses that printer
as ORIGINAL. Staff may keep ORIGINAL or intentionally select OVERRIDE and
record a reason. Both choices are drafts until a separate production approval.

Routine orders may continue via Teeinblue Confirm & Send. A future limited
Warmistry pilot must exclude the same orders from Teeinblue sending.

## Explicit source evidence and API gap

The existing Shopify Staging database contains Teeinblue SKU, variant and
design URL, but not a validated Product Base → printer field. The Teeinblue
read API code has not proved a provider-assignment response contract.
Consequently this release does not invent a source printer from SKU, title,
or mapping.is_default.

Employees manually inspect Teeinblue Product Base and record the provider
and a non-sensitive Product Base reference, marked STAFF_PRODUCT_BASE.
TEEINBLUE_API is reserved for an adapter after the actual read API
response is documented and tested.

## Data and screens

New migration routing.0005 adds:
- TeeinblueProviderAssignment: one Product Base printer per order line,
  method, reference, version, timestamp and recorder.
- StagingRoutingPlan: one ORIGINAL/OVERRIDE draft per line, selected
  provider, source-version snapshot, optional mapping and staff reason.
- StagingRoutingEvent: append-only events for source and routing changes.

Dashboard → Shopify order → Artwork & nhà in → per-line link
'Giữ nhà in gốc / Đổi nhà in (nháp)'.

The Shopify Staging review retains historical employee verification and now
permits keeping the original provider as the destination. A source change
invalidates any existing draft. Mappings are exact SKU + purchased variant
+ selected provider. Missing mappings do not silently enable production.

## Safety

No live Create Order, Cancel, tracking, Shopify Fulfillment Update or email.
Staff notes are not API proof of manufacturing. Shopify FULFILLED/tracking
blocks new drafts, including ORIGINAL. Live sends remain hard-disabled.

## One-command update

Pull origin, stop Django and run from the repository root:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1

The script installs requirements, checks for migration drift, runs all
routing tests, then applies the new routing.0005 migration, reads local
audits and starts the server. Existing rows are not modified or backfilled.
