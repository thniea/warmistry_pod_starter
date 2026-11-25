# Warmistry Operations handoff

As of November 21, 2026, the code was ready for technical testing. Live production had not started.

## Implemented at handoff

1. A standalone FastAPI site with a Jinja/CSS interface, administrator and staff sign-in, and protected sessions.
2. Storage for orders, customers, personalization properties and Shopify and Teeinblue print file links.
3. SKU mapping and manual provider selection for Printify, Printway and Dreamship. Staff verified the provider for each product.
4. Review of each design file, entry of the `SEND` confirmation and a final check before creating a provider order.
5. One job per order and provider with a reference for a single submission. API responses supply status, shipments and tracking. Jobs with uncertain outcomes require reconciliation.
6. Render cron sync every five minutes and Shopify and Dreamship webhooks. Cron performs sync only.
7. Docker, a Render Blueprint and GitHub Actions tests on push.

## Verification at handoff

- All 15 simulated tests passed, covering CSRF and HMAC, artwork approval, Printify and Dreamship payloads, duplicate prevention, multi-sided artwork URLs and provider order ID reconciliation.
- No tests had used live store credentials or orders.
- Printway V3 endpoints still needed confirmation from the provider.

## Account owner actions identified at handoff

- Place the code on a separate branch of the private GitHub repository and approve the merge according to store procedures.
- Connect Render to GitHub and approve any paid services required by the platform. Configure secrets and the HTTPS `PUBLIC_URL` on the host.
- Configure the Shopify store domain, client ID, client secret, webhook signing secret, and `read_orders` and `read_customers` access.
- Supply the Teeinblue Seller API key and confirm the order data format and the field for the provider assigned to the Product Base.
- Supply the Printify token and Shop ID, the Printway token and V3 documentation, and the Dreamship API key and signing secret.
- Check whether Teeinblue dispatches automatically and disable duplicate dispatch paths before authorizing live production.
- Approve the sample print and test costs and decide when to turn off `PROVIDER_TEST_MODE`.

## Assumptions and decisions at handoff

- One Shopify store and one dedicated database.
- Staff can review and dispatch orders. Administrators manage staff, modify SKU mappings and reconcile submissions with uncertain outcomes.
- Provider tracking syncs to the dashboard. Writing fulfillment information back to Shopify was outside the implemented scope.
- Missing Printway API paths block dispatch. Write endpoints are tested without using real orders.
- Artwork files are stored as HTTPS links. The original implementation did not download the files to the database or GitHub.
- Tests use fixtures. The repository contains no real customer information.

The application is in `app/`, tests in `tests/`, deployment configuration in `render.yaml` and CI configuration in `.github/workflows/ci.yml`.
