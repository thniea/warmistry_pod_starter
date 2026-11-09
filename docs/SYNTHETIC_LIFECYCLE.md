# Synthetic provider fulfillment lifecycle

The simulated fulfillment lifecycle is independent of all provider APIs.
For existing DEMO-ROUTE-001 and SIM-FUL records, staff can test:

- SIMULATED -> SIM_ACCEPTED (ACCEPT)
- SIM_ACCEPTED -> SIM_PRODUCING (START_PRODUCTION)
- SIM_PRODUCING -> SIM_SHIPPED (MARK_SHIPPED)
- SIMULATED or SIM_ACCEPTED -> SIM_CANCELLED (CANCEL)

The UI is at /routing/demo-lifecycle/ and requires a Django staff login.
It is safe only for DEMO-ROUTE-* with no Shopify ID and an actual
SIMULATION dispatch attempt. Rows are locked transactionally and duplicate
or invalid transitions fail without creating extra events.

MARK_SHIPPED only changes the synthetic tracking validation_status
to Simulated_Shipped. Tracking code remains SIM-TRACK-*; no carrier
API, Shopify fulfillment, or email is called.

This is NOT evidence of printer production or shipment.
No real order cancellation is performed.
