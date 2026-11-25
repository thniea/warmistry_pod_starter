# Warmistry Operations

Warmistry Operations imports orders from Airtable, with Shopify as a fallback. Staff review Teeinblue artwork before submitting orders to Printway or Dreamship. Provider status and tracking sync back to the dashboard.

[Shift procedures and troubleshooting](docs/VAN_HANH.md)

## Setup and deployment

The application uses Python 3.12, FastAPI, Jinja, CSS and SQLAlchemy. Production runs on PostgreSQL, with SQLite for local development. Docker, Render web and cron services, and GitHub Actions handle deployment and testing. Store customer data and API secrets outside GitHub. No live accounts were connected when the project was created.

### Local development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
python -m app.cli hash-password
# Set ADMIN_PASSWORD_HASH to the hash printed by the command.
# Export the variables in .env using your shell or dotenv.
export SESSION_SECRET=$(python -c 'import secrets;print(secrets.token_urlsafe(64))')
export ADMIN_EMAIL=owner@example.com
export ADMIN_PASSWORD_HASH='REPLACE_WITH_HASH_FROM_CLI'
uvicorn app.main:app --reload
```

Open http://localhost:8000. You can use the interface with an empty database before configuring Shopify credentials. On first startup, the application creates the administrator account from the email and password hash in the environment. There is no default password.

### Production and GitHub

1. In the private Warmistry GitHub repository, this FastAPI application can live in `standalone/warmistry-operations/` on a feature branch alongside the existing Django application. Its Render Blueprint is at `standalone/warmistry-operations/render.yaml`. Each service uses its corresponding `rootDir`. Adjust `rootDir` and the Blueprint path if using a separate repository.
2. Set secrets in the hosting platform's secret manager. GitHub stores the code and CI workflow. Set `PUBLIC_URL` to the HTTPS domain assigned by Render. It must match the frontend origin for CSRF protection.
3. The Blueprint defines PostgreSQL, the website and a cron job running every five minutes. GitHub Actions tests each push. The Blueprint enables automatic deployments after the repository and branch are connected to Render and approved. Provisioning paid services requires authorization.
4. The first version creates an empty schema. Plan migrations for future database upgrades, back up PostgreSQL regularly and restrict access.
5. Keep `PROVIDER_TEST_MODE=true` until a sample order passes QA and the owner authorizes live production. Dreamship test orders incur no charge. Test mode blocks live submissions to Printify and Printway.

## Order workflow

A Teeinblue Product Base identifies the product associated with a Shopify SKU. When an order arrives, the application reads the customer and line item properties, including `_tib_design_link_1`, and applies the provider mapping. Staff check the artwork and variant, approve the print file and reconcile the order. They tick the reconciliation checkbox, submit the order and confirm the provider in the dialog. The API then creates one job per provider for the order. The five-minute cron job or a Dreamship webhook updates tracking.

Teeinblue provides a public API for reading orders. Its separately published `partner-api-docs` cover the Print Partner API. The original integration read artwork URLs from Shopify properties and note attributes pending verification of the Seller Order Detail schema. Configure `TEEINBLUE_API_KEY` and `TEEINBLUE_ORDER_URL_TEMPLATE` once the provider verifies the seller endpoint. [Public API for retrieving Teeinblue data](https://support.teeinblue.com/en/article/public-api-to-retrieve-teeinblue-data-1e3y72c/) · [Sending orders to fulfillment providers](https://support.teeinblue.com/en/article/send-orders-to-fulfillment-providers-zqp1s0/)

**Before live dispatch**, check which system is sending orders. At the time of the initial setup, Teeinblue managed and submitted orders directly. Disable its direct dispatch path and check other POD apps for duplicate submissions before sending a real order from Warmistry Operations. Shopify sync imports orders without dispatching them.

### Product Base and SKU

Shopify line items may lack the provider ID, blueprint or print areas from the Teeinblue Product Base. The application stores a `provider_hint` when available. Routing requires a confirmed SKU mapping or a manual assignment. For a new SKU, use the provider and SKU management page or the mapping section on the order details page.

### Printify

The original integration creates a personalized order with `print_provider_id`, `blueprint_id`, `variant_id`, `print_areas: {front:url}` and a reference. Each print area uses its own artwork. Check **Order Approval** in Printify because production may incur charges. [Printify API](https://developers.printify.com/)

### Printway

The V3 payload includes `item_sku`, `variant_id`, `made_in_location`, `product_location`, `unfulfill_quantity`, `artwork_front` and the shipping address. The V3 base URL is `https://apis.printway.io/v3`. Verify the create and detail paths and response format against the account's API access. Older public documentation and the community SDK do not establish the endpoint versions for this account. Missing `PRINTWAY_CREATE_PATH` or `PRINTWAY_DETAIL_PATH` blocks dispatch. Tracking is polled after reconciliation. [Printway API migration notice](https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system) · [Community SDK](https://github.com/sellersmith/printway-sdk)

### Dreamship

The integration supports POST `https://api.dreamship.com/v1/orders/`, `reference_id`, `test_order=true`, `item_variant` and a list of `print_areas`. Webhooks use HMAC SHA256. Polling provides a fallback for status and tracking. [Dreamship API](https://dreamship.com/solutions/api) · [Create order](https://docs.dreamship.com/reference/createorder)

### Security

- Sign-in uses Argon2id password hashes. Forms use CSRF protection. Signed, HTTP-only cookies require HTTPS in production. Five failed attempts within 15 minutes trigger a limit by account and IP.
- Administrators can add staff, configure mappings and view integration status. Staff can approve and submit orders according to their permissions. API secrets and customer data belong in the private server environment or database.
- Shopify order webhooks verify the HMAC and shop domain. Dreamship webhooks verify the HMAC. The public endpoint rejects unauthenticated Printway webhooks.
- When the outcome of a create request is uncertain, check the submitted reference against orders at the provider before retrying. New submissions use the exact Shopify order name, including the `#`, in Dreamship's `reference_id` and Printway's `order_id`. For previous submissions, use the reference recorded at submission.
- Artwork stays outside GitHub. Only signed-in users can see the HTTPS file links in the application. Staff should open the files before approving them.
- Shopify classifies customer data as protected. Production operations require the appropriate Shopify permissions and policies for privacy, retention and deletion.

### Production readiness at the original handoff

- No Shopify, Teeinblue or provider credentials were available. Tests used fixtures and simulated HTTP. Live orders and webhooks had not been tested.
- The Printway V3 endpoints required verification against account permissions.
- The Teeinblue Seller API Order Detail schema required verification. The Shopify Order API provided a fallback through `_tib_design_link_*`.
- Tracking updated **Warmistry Operations**. Writing fulfillment back to Shopify would require the mutation appropriate for Shopify fulfillment orders.
- The handoff identified more granular permissions, consistent handling of multi-shipment webhooks and versioned database migrations for larger deployments.

## Testing

```bash
pytest -q
```

Fixtures cover importing without dispatch, retrieving Teeinblue artwork, approving files, blocking submissions with missing mappings, mocked provider API calls, duplicate prevention, storing snapshots, receiving status and tracking, Shopify webhook protection, sign-in CSRF and staff roles.

## Implementation and access as of November 21, 2026

- **Implemented.** The FastAPI site and administration pages, data schema, Shopify webhook HMAC and GraphQL reads, normalized Teeinblue Shopify properties, file approval, per-job dispatch locking, Printify and Dreamship integrations, and a Printway V3 adapter with configurable verified endpoints. The project also included five-minute polling, password and role controls, Docker, GitHub Actions and a Render Blueprint.
- **Tested.** All 15 automated tests passed with fixtures and simulated HTTP. `python -m compileall -q app` passed. Live accounts and production submissions had not been certified.
- **Access.** The original development session did not have access to the GitHub repository, Render account or live API keys. The repository was prepared for connection and automatic deployment. Pushing code, launching the site and syncing live orders were pending.
- **Printway.** The account owner needed to provide verified V3 create and detail paths. The team did not try guessed create endpoints.
- **Teeinblue.** The live account had not been checked for the Product Base provider in order API responses. Routing relied on SKU mapping or staff assignment. Shopify provider hints alone could not trigger dispatch.
- **Production dispatch.** With the default `PROVIDER_TEST_MODE=true`, Printify and Printway live submissions were blocked and Dreamship submitted a test order upon confirmation. Live production required approval and disabling duplicate Teeinblue dispatch paths.
- **Status and tracking.** Provider updates were synced to Warmistry Operations. Shopify fulfillment writeback was outside the implementation.
- **Multiple print files.** Teeinblue can return several URLs, such as `_tib_design_link_1` and `_2`, without identifying their sides. If both refer to a single print area, dispatch is blocked. Staff can enter `front|https://...` and `back|https://...` on separate lines to assign the correct positions.
- **Secrets.** Keep API tokens in the hosting platform's secret manager and out of source code, issue trackers, email and public chat.

## Airtable order source (November 22, 2026)

Airtable is the primary read-only order source. Its records sync into PostgreSQL. Staff manage file approval, SKU mapping, providers, status and tracking in Warmistry Operations. The importer leaves Airtable records untouched and syncing does not dispatch orders.

Configure **both Render services** (web service and cron job):

- `ORDER_SOURCE=airtable`
- `AIRTABLE_BASE_ID=app...` for the Warmistry 2026 base.
- `AIRTABLE_TOKEN=pat...` in the Render environment only. Keep the token out of GitHub.
- `AIRTABLE_SYNC_INTERVAL_MINUTES=15`. Cron still runs every five minutes and reads Airtable when the configured sync interval elapses.
- The default tables are `[Sync] Orders`, `[Sync] Order items`, `[Sync] Product Management` and `[Sync] Customer`. Override different names using `AIRTABLE_ORDERS_TABLE`, `AIRTABLE_ITEMS_TABLE`, `AIRTABLE_PRODUCTS_TABLE` and `AIRTABLE_CUSTOMERS_TABLE`.
- Use `AIRTABLE_FIELDS_JSON={}` or supply a JSON override for different field names, for example `{"orders":{"id":"Order ID","number":"Order Number"},"items":{"order_link":"Order","design":"Design Files"}}`.

Create an **Airtable Personal Access Token** with the scopes `data.records:read` and `schema.bases:read`, limited to the Warmistry 2026 base. Avoid using the old Shopify app token or granting Airtable write permissions. [Create an Airtable token](https://airtable.com/create/tokens)

Open the connections page, check Airtable and review the column report. Confirm the schema before starting the Airtable sync. At the time of initial configuration, the live account's field names and relationships still needed verification. The importer relies on the configured link between orders and items. It skips and counts orders without items and stops the import if none of the items link to orders. Staff QA and mapping remain required.

The Airtable API limits requests. The initial test interval is 15 minutes. Adjust it for record volume and the Airtable plan. List requests return up to 100 records per page. The importer limits each run to 100 pages per table and rejects partial syncs that exceed that limit.

**Artwork and print files.** Design, Artwork and Print file fields are normalized as HTTPS links. Airtable attachment URLs can expire. Before approval, use the final Teeinblue print link or storage with a stable URL. A provider listed in Product Management is a hint. Production requires a confirmed SKU mapping or staff assignment.

With `ORDER_SOURCE=airtable`, the application skips Shopify webhooks and Shopify cron polling. Existing Shopify settings are retained for fallback. Keep `PROVIDER_TEST_MODE=true` during integration.

### Enriching Airtable orders with the Teeinblue Seller API

After Airtable orders, order items, product management and customer records load into PostgreSQL, cron can read additional details from the **Teeinblue Seller Public API**. This read-only connection is independent of the **Print Partner** API used by providers to receive orders.

Set the following on the **Render cron job only**. Keep tokens and token-bearing URLs out of source control.

- `TEEINBLUE_API_KEY` holds the key from **Teeinblue Portal → Extras → Integrations → Teeinblue API keys**. Grant read access to orders (`orders:read`) where available.
- `TEEINBLUE_ORDER_URL_TEMPLATE` holds the verified Seller API GET Order Detail URL from the account documentation, with `{order_id}` in place of the order ID. Only HTTPS on `api.teeinblue.com` is accepted. Order creation endpoints and `partner-api-docs` are unsuitable for this setting.
- `SHOPIFY_SHOP_DOMAIN` is the store's .myshopify.com domain if the Seller API returns a store name for verification.

Every five minutes, cron rotates through stored orders and makes up to 10 order API GET requests. This process uses verified read endpoints. When the key or endpoint is missing, the log reports `missing_api_key` or `missing_verified_seller_endpoint`. Keep secrets out of chat.

**Matching rules.** The Teeinblue response must contain a Shopify order ID that exactly matches the imported Airtable order. Each item must match by Shopify line item ID or a unique SKU/variant. Ambiguous relationships are skipped. Artwork URLs must use HTTPS. A file change invalidates prior QA. The provider name from Teeinblue is stored as a `provider_hint` for staff review. Matching fills empty fulfillment fields. Previously submitted order snapshots are retained, and changes to production data are flagged for reconciliation.

The Seller API may require another endpoint or JSON format. The importer handles recognized fields and requires the Shopify order ID in the response. Verify the data using read-only access to a real order before relying on it for production dispatch.
