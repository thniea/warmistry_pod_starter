Warmistry POD – Teeinblue Seller Reconciliation

Seller API GET /openapi/v1/orders?s=<display name> and GET /openapi/v1/orders/{orderId}?include_customization=true are read-only. Distinguish from Print Partner API. A display order name such as WIT1236 must first be searched; direct detail expects a numeric Teeinblue ID or platform ID.

Dashboard → Shopify order → Đối chiếu Teeinblue API ↔ Shopify. The staff member can search, preview and explicitly save sanitized metadata only when platform_order_id exactly matches the Shopify GID suffix and order_name matches. If configured, Shopify shop domain must also match. Incorrect IDs fail closed.

Migration routing.0007 adds TeeinblueOrderReconciliation and TeeinblueReconciliationEvent; this never overwrites Shopify order rows or Provider Product Base assignments. Only whitelisted structural field names, sanitized statuses, count, and a metadata fingerprint are saved. Customer names, shipping addresses, email, design URLs, raw Teeinblue JSON and API keys are NEVER stored.

The design structure flag is NOT print-ready verification. Teeinblue order fulfillment status is NOT proof the supplier received no job. The schema does NOT confirm Product Base default provider, therefore no automatic provider assignment is made. ORIGINAL/OVERRIDE continues to require staff source confirmation. No provider Create/Cancel or Shopify writes. Live Send stays disabled.

Pull main, stop Django and run: powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\verify_and_start.ps1
