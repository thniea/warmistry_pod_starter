# Batch core: Artwork + Routing Decision (safe MVP)

This single release includes one core QA command, staff-only upload preflight
for PNG/JPEG/PDF, a fail-closed three-provider decision engine, and tests.
No external requests, order creation, cancellation or Shopify writes.

## Safe local access

Operations Dashboard → Artwork & nhà in → Technical Check for a specific line.
URL pattern: /routing/shopify/<order_id>/line/<line_id>/artwork-check/

The operator must supply target width and height in millimeters and minimum
DPI. These are **unverified reference thresholds**, not authenticated vendor
specifications. PASS_BASIC is only a pixel-density check. The operator must
verify original provider stop/cancel, actual material, print area, bleed, ICC,
shipping eligibility and printer acceptance separately. PDFs are checked for
readable one-page structure and media-box only: embedded raster DPI, font,
print bleed and ICC cannot be inferred.

No Teeinblue design URL is fetched; uploaded files are not retained by the
application. Django may use a request-scoped temporary upload file, which is
cleaned up after processing. Do not use confidential customer artwork on an
untrusted or production-exposed dev server. No real order is authorized.

## Run all core checks once

After Pull main on Windows, in the directory containing manage.py:

    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1

The script installs requirements (including Pillow and pypdf), checks Django and schema drift, runs the routing tests, audits
100 locally synced orders, reviews mappings, prints core readiness and starts
the Django development server. No migrations are required for this release.

Core source changes do not implement live Shopify, Teeinblue, Printify,
Dreamship or Printway integrations, idempotency or network reconciliation.
