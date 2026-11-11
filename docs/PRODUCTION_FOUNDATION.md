# Warmistry POD Production Foundation – operator facts and gates

Confirmed operational inputs: Teeinblue does not automatically send
orders; a human must click Confirm & Send. The operator reports API
access to Printify, Dreamship and Printway.

This does NOT establish that a particular historical order was never
sent manually. Shopify UNFULFILLED is not proof that Teeinblue did not
send to the print provider. #WIT1099 has Fulfilled/tracking evidence;
do not re-send it.

## Critical unresolved architecture choice

One system must own production dispatch:
A. Teeinblue staff Confirm & Send is authoritative. Warmistry reads,
audits and provides decision support only.
B. Warmistry staff approves and Warmistry sends through provider API;
for those same orders, staff must not also use Teeinblue Confirm & Send.

This choice must be resolved before any live order-create integration.
Live CREATE/CANCEL/Shopify UPDATE remains hard-disabled in
routing/provider_transport.py. Merely having credentials does not
authenticate a specific account, confirm API scopes or enable writes.

## Read-only diagnostics

From Operations Dashboard -> Artwork & nhà in -> Production Readiness:
 /routing/shopify/<local-order-id>/production-readiness/

Local commands in project directory:

    python manage.py production_readiness
    python manage.py production_readiness --order-id 99

The numeric order-id is a SQLite local primary key, not a Shopify order
number. No network, customer data, secrets or API writes are involved.
Environment variable presence is not a credential verification. Use a
local gitignored .env for API keys, never a public repository or chat.

## Production phases after single-dispatch decision

1. Verify Shopify fulfillment-order scope and Teeinblue order/source status,
   including proof of manual submission or cancellation.
2. Verify three provider merchant-specific API contracts, catalog, product
   variants, artwork and sandbox/test procedures.
3. Implement PostgreSQL-backed dispatch intents and unique constraints,
   independent owner approval and immutable event log. Freeze payloads
   before sending; reject stale approvals.
4. Handle ambiguous POST timeouts as UNKNOWN, reconcile external Order ID
   before retry; never issue a blind duplicate POST.
5. Authenticate/deduplicate webhooks and reconcile tracking; update Shopify
   only after provider evidence and legal permissions.
6. Perform negative tests, sandbox UAT, backups/incident runbook and
   explicit controlled live activation.

Run the existing one-command QA from PowerShell after Pull origin:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1

No new migrations in this read-only foundation.
