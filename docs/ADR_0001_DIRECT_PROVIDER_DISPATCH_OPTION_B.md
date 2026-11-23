# ADR-0001: Warmistry Operations owns provider dispatch (Option B)

Date: 2026-11-23
Status: ACCEPTED by store owner; implementation rollout remains gated.

## Decision
Warmistry Operations is the single production-dispatch owner for eligible orders. Shopify is the commerce/order source; Teeinblue supplies personalization, print-ready artwork and reconciliation metadata. Warmistry Operations sends approved orders DIRECTLY to Printify, Printway or Dreamship using the provider's separate API credentials. Operators must NOT also click Teeinblue **Confirm & Send** for the same lines.

## Confirmed operational behavior (owner report, 2026-11-23)
A newly appearing Teeinblue order is NOT automatically forwarded to a print provider: staff must explicitly click the manual confirmation/send action. Under Option B, staff must leave this action unused for all orders assigned to Warmistry Operations. This does NOT prove historical or exceptional orders were never manually submitted; every order still requires reconciliation before direct provider Create.

Existing Teeinblue-to-provider API connections are not equivalent to verified independent credentials for Warmistry.

## Non-negotiable source isolation
- Before first live dispatch, prove Teeinblue has NOT sent the relevant line to the original provider (including historical manual sends), or prove remote cancellation is successful. Shopify UNFULFILLED is not proof of no dispatch.
- Preserve Product Base's source provider as observed evidence; do not infer or overwrite its original assignment from the collection name, SKU description or desired route.
- Send only fully paid, approved, unfulfilled, noncancelled eligible lines after verified SKU/variant/material/print area matching and artwork quality checks.
- One immutable reference / provider order attempt per approved group. Persist DB reservation BEFORE external write. On timeouts, mark UNKNOWN/REVIEW and reconcile provider reference; do not blindly resend.
- Split by provider and merge eligible same-provider lines where supported; retain partial fulfillment and multi-shipment tracking.
- Keep provider cancellation and Shopify fulfillment/tracking updates separately approved and evidence-based. No synthetic tracking on live orders.
- Keep credentials only in local/hosting secret storage, not Git; logs must exclude PII, secrets and print file URLs.

## Current repository readback at acceptance
- This is a **Django** application, not the older FastAPI handoff prototype.
- routing/printify_pilot_production.py contains an explicitly gated, owner-reviewed one-line/one-unit Printify Create/Send pilot.
- routing/dreamship_dispatch.py contains an explicitly gated grouped Dreamship dispatch pilot.
- routing/provider_transport.py has a fail-closed general-purpose dispatch barrier.
- Printway currently has GET/readiness/catalog flows, NOT a verified live Create contract.
- No evidence that production provider credentials, merchant-specific capabilities or safe cutover have been validated by this ADR. NO provider orders were submitted as part of this decision.

## Implementation sequence (do not bypass)
1. Read-only per-order reconciliation: Shopify + Teeinblue + each original provider, including historical submission state and the original Product Base mapping.
2. Independently verify provider credentials, API scopes and merchant catalog IDs for all three providers; secure independent Printway token without rotating Teeinblue's existing token.
3. Confirm print-ready artwork, exact glass/ceramic/acrylic etc material, shape, dimensions and multiple print areas for the target provider.
4. Introduce or reuse DB-backed dispatch reservation, independent QA approval, stable external reference and UNKNOWN reconciliation across provider adapters.
5. Run negative/regression tests and provider-approved sandbox/test orders. Require separate explicit approval and cost ceiling for each live pilot; leave broad automatic dispatch disabled.
6. After proof of live creation, implement authenticated shipment/status synchronization and Shopify fulfillment writes, ensuring no duplicate customer email.

## Acceptance tests for cutover
- Same order/line cannot be submitted twice by Teeinblue and Warmistry.
- Wrong material, SKU, print area, missing artwork or missing address always blocks.
- Request timeout cannot trigger a second create without remote reconciliation.
- Split shipments and partial fulfillment do not mark the entire Shopify order fulfilled prematurely.
- Provider API outages cannot cause automated uncontrolled retries or release PII in logs.
- All three vendors produce real, separately verifiable provider order IDs, only after an owner-approved pilot.

Owner selection of Option B is NOT consent to place or pay for any real production order.
