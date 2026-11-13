# Automatic artwork & catalog preflight

From the Shopify order review, open Artwork & Catalog Preflight for a line. Choose a provider for comparison, not routing. File-only, catalog-only, or both can be checked explicitly. No remote calls on page load; no database updates or order writes.

Remote file: only the stored Shopify design_url for that line, never customization_image_url or user-submitted URLs. The page displays only the hostname. Verify it is the actual Teeinblue design CDN in the merchant portal, then configure ARTWORK_TRUSTED_HOSTS=exact.hostname in local .env and restart. Empty by default. Exact host allowlist, HTTPS/TLS certificate validation, public-only DNS answers, direct IP-pinned connection, no proxy or redirect, bounded read 8 MiB / 40 MP, PNG/JPEG only. File bytes and URL are not persisted. Manual PDF check remains available. File not rendered/expired or redirect requires manual investigation.

Printify catalog variants endpoint returns placeholders with pixel width/height: https://developers.printify.com/. A unique exact variant and unique print_area_key are needed to compare. Inactive/unverified mapping may be inspected but not activated. Catalog pixels are NOT physical DPI or print approval. Printway reuses existing catalog detail read (POST /products/detail is read-only), reports area keys without guessing units. Dreamship catalog schema and Teeinblue Product Base API assignment not verified; manual source verification remains. No arbitrary source/provider inference. Results transient; pilot approvals still require independent checks. No live send, cancel, tracking, or Shopify writes. No migration.

Source: https://support.teeinblue.com/en/article/general-settings-page-vuj90r/ confirms rendered design URL sync to Shopify and render delay.
