# API Connection Center — Warmistry POD

This page adds staff-initiated **GET-only** connection checks for Printify,
Dreamship, Printway and Teeinblue Seller API. Shopify Staging remains handled
by its existing ingestion/fulfillment audit.

**No request is made just by viewing the dashboard.** Staff presses one
provider button on /routing/connections/ and receives only non-PII
metadata. No token, JSON body, shipping address, artwork URL, or customer
order details are displayed or stored.

Supported fixed read endpoints:

- Printify: GET https://api.printify.com/v1/shops.json
- Dreamship: GET https://api.dreamship.com/v1/shops/?limit=1&page=1
- Printway: GET https://apis.printway.io/v3/products/list?limit=1&page=1
- Teeinblue Seller API: an operator-verified endpoint template in
  TEEINBLUE_ORDER_GET_URL_TEMPLATE under api.teeinblue.com/openapi/v1/,
  containing {order_id}. Public Print Partner API is **not** Seller API.

Only the Dreamship probe is new; Printify, Printway and Teeinblue reuse
existing read-only adapters. Do not paste keys or customer PII in chat.
The local .env is excluded from Git. Missing credentials result in an
error on the chosen provider only; all other features remain operational.

A GET 200 does not verify creation permissions, SKU mapping,
Teeinblue Product Base assigned-provider data, print-ready artwork,
provider cancellation status or delivery costs. This release includes
no production writes. All provider CREATE/CANCEL and Shopify writes
remain hard-disabled.

CLI (opt-in, not executed by automated QA):

    python manage.py check_dreamship_connection

Visit Dashboard > API Connections (GET). Normal orders continue through
Teeinblue. Only 1-2 new, explicitly isolated pilot lines could eventually
be sent through Warmistry after independent approval and vendor testing.

References (consulted 2026-11-11):
- https://developers.printify.com/
- https://docs.dreamship.com/reference/listshops
- https://support.teeinblue.com/en/article/public-api-to-retrieve-teeinblue-data-1e3y72c/
- https://printway.io/en/blogs/notification-of-migration-to-the-new-printway-api-system
