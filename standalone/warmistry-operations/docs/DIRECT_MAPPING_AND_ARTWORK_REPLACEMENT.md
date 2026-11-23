# Warmistry Operations — Direct supplier mapping and artwork replacements

Updated: 2026-11-23. Source branch: feature/standalone-warmistry-operations-20261121.

## Scope and safety
- Only Printway and Dreamship are eligible for new production dispatch. Printify remains retired.
- No new production orders were created by the implementation.
- A staff upload is separate from the original Teeinblue file URL. The original stays in Item.designs_json. Upload metadata lives in a separate artwork_overrides table, one row per order line + print area.
- Replacing or restoring a file clears the line's existing QA approval and requires another review.
- Every line is compared to an approved provider-specific SKU / variant / print area mapping before dispatch; no inference from Teeinblue IDs.
- Orders with previously submitted / uncertain provider jobs reject edits. Timed-out supplier creates are never automatically retried.

## API / catalog readback
- Dreamship GET https://api.dreamship.com/v1/items/ returned HTTP 200 and a JSON paging/data structure. Item fields include id, name, print_areas.
- Printway GET https://apis.printway.io/v3/products/list returned HTTP 200 and JSON fields including data/variants.
- At the 2026-11-23 audit, database reported zero verified DirectSku, zero Mapping and zero active Item assignments for both vendors. There is no basis to auto-approve real product mappings.
- Printway V3 CREATE and DETAIL endpoint paths remain merchant-documentation-dependent; never invent them.

## Staff workflow
1. Receive order from Shopify / Airtable, review original Teeinblue design links.
2. Confirm actual supplier SKU/Item, variant, material, dimensions and every print-area key in the provider's catalog. Save a draft then explicitly approve a DirectSku mapping.
3. In order detail, select correct supplier and print area. Upload a PNG/JPEG replacement (up to 12 MiB) when needed. The original design remains accessible.
4. Preview the replacement using authenticated Warmistry Operations, check orientation/material/resolution, then perform QA review.
5. In TEST mode no Printway orders are submitted and Dreamship only permits controlled test_order=true orders. Real Send stays gated by independent ENABLE_LIVE_DISPATCH and an explicit administrator confirmation.
6. Tracking / status must be reconciled from true supplier data before updating fulfillment.

## Configure private object storage
The Render Web Service needs an S3-compatible private bucket such as Cloudflare R2 or Amazon S3. Do not use Render's ephemeral filesystem. These keys exist on Render and are intentionally blank:

- ARTWORK_S3_BUCKET — exact private bucket name
- ARTWORK_S3_ENDPOINT_URL — HTTPS S3 endpoint for the account and provider
- ARTWORK_S3_REGION — provider's region, e.g. auto for R2
- ARTWORK_S3_ACCESS_KEY_ID — bucket-scoped access key
- ARTWORK_S3_SECRET_ACCESS_KEY — bucket-scoped secret

Create an isolated, private bucket and key scoped to GetObject, PutObject, DeleteObject for the replacements prefix. Never use a publicly listable bucket. Do not paste credentials in chats or GitHub. The application will stream a staff-only preview and generate 7-day presigned HTTPS URLs on supplier creation. Confirm with each print provider that its fetch timing is compatible with presigned URL expiration; otherwise use a provider-approved durable delivery workflow before live shipping.

Uploads are disabled in the UI until these settings are present. Accept PNG/JPEG artwork only; PDF not yet supported. Provider print-ready dimensions/DPI must still be verified manually.

## Runbook
1. Validate production startup/deployment is LIVE after new branch commit.
2. From /mappings, create a draft Printway or Dreamship mapping, then approve only after checking authoritative supplier IDs. Never use dummy values.
3. Test upload with noncustomer sample art after configuring bucket. Verify original link unchanged, replacement preview accessible to logged-in staff, QA reset, restore operation and server-side rejection of already-submitted jobs.
4. Confirm worker/Cron has separately scoped read credentials for provider tracking (Web Service credentials are not automatically shared).
5. Keep PROVIDER_TEST_MODE=true and ENABLE_LIVE_DISPATCH=false until end-to-end UAT is approved.

## Further checks required
- Verify Printway V3 merchant-specific Create and Detail paths + exact payload fields with Printway documentation; GET catalog 200 alone is not proof of order-write compatibility.
- Verify exact Dreamship item variants, print-area keys and supported image specs from catalog before approving a mapping.
- Configure S3 and test upload. No user-provided object storage credentials are currently available in this project.
- Verify Teeinblue staff did not previously click Confirm & Send for any line that could be directly dispatched.
