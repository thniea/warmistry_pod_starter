# Controlled Pilot Foundation — Warmistry POD

The normal business path still uses Teeinblue Confirm & Send. Warmistry
inherits the Teeinblue Product Base provider and allows ORIGINAL or explicit
OVERRIDE routing. Only up to TWO new Shopify staging lines may be allocated
to a separate Warmistry pilot; the same lines must not also be sent by
Teeinblue.

This release adds three database tables: PilotDispatchIntent (one per
Shopify line, max two lifetime requests), PilotDispatchReservation (one
idempotency reference per line, no network), PilotDispatchEvent (history).
A staff user requests a pilot, a DIFFERENT Django superuser reviews it
offline, and that owner can reserve one idempotency reference. The workflow
blocks fulfilled orders, changes to Product Base, stale source/route plans,
incomplete local mappings and missing source verification before owner review.

This is explicitly NOT permission to incur manufacturing charges. No API
Order Create, Cancel or Shopify fulfillment update is performed by any step
of the pilot. The current hard stop in routing/provider_transport.py
remains unchanged. Offline reservation is not an external provider order ID.

Get there from Dashboard -> Shopify order -> Giữ nhà in / Đổi nhà in ->
Pilot Control & Approval.

Migration routing.0006 creates metadata-only tables. After GitHub Desktop
Pull, run the existing all-in-one command:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1

Remaining production prerequisites: verified Teeinblue assignment API,
proof no Teeinblue manual send for the pilot lines, provider production
schemas and test environment, exact print-ready file, customer shipping and
cost approval, webhook auth, reconciliation on ambiguous API timeout, and
production-grade PostgreSQL transactional enforcement of the two-line cap.
SQLite is not a concurrency-safe production ledger.


## Verified provider precautions (public documentation, 2026)

- **Teeinblue:** Public seller API can retrieve orders and design URLs.
  Its *Print Partner API* describes fulfillment provider-side integrations;
  it is a different contract and cannot be assumed to expose the seller's
  Product Base provider assignment. Record the printer explicitly until
  the seller API response schema has been verified.
- **Printify:** New shops may enable automatic order approval. If this is
  enabled, an order created through API can advance automatically into
  production after the configured approval delay, even WITHOUT calling
  the separate Send to Production endpoint. Confirm Order Approval is
  MANUAL before any live API Order Create test.
  https://developers.printify.com/
- **Dreamship:** Documented test_order=true marks an order as test
  (not billed or fulfilled), and reference_id must be unique for
  non-cancelled orders. This is a suitable controlled sandbox candidate,
  but requires verified credentials and complete payload/address.
  https://docs.dreamship.com/reference/createorder
- **Printway:** Verify v3 account-specific order creation, image,
  cancellation and pricing contract before any write.

None of these precautions authorizes live API writes in this release.
