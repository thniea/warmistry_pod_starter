# Warmistry order operations

## Start a shift

1. Open **Connections**. Check the active order source, the last Teeinblue sync and the last provider status update. If the timestamps stay the same for several five-minute cycles, ask an administrator to check the Render web and cron logs.
2. Open the reconciliation queue on the **Overview** page. For each order, check the status of each item in Teeinblue, fulfillment in Shopify and the order ID at the provider. If a provider order ID exists, track that order. If sources disagree, record the reference and your findings in the order notes.
3. Open the file review queue on the **Overview** page. The main count shows line items. The count below shows orders. A single order can contain several items and print areas.

## Review and approve an order

1. Check payment, remaining quantity, the shipping address and the original provider assigned in the Teeinblue Product Base.
2. Compare the SKU, variant, material, dimensions, shape and number of printed sides. An authorized mapping operator verifies the variant ID and print areas in the Printway or Dreamship catalog. Keep the item in reconciliation if evidence is missing. For a SKU originally assigned to Printify, verify the replacement and check the original provider before releasing it for production.
3. Open each print image on the order details page. Check names, personalized photos, front and back, orientation and pixel dimensions. If a file needs correction, replace the file for that print area, check the new image and approve it again. Use the restore action to return to the Teeinblue original.
4. Read the detailed checks for each provider. Once the mapping, file and address are correct, select **Approve print file**. If the order has changed, reload it and repeat the checks.

## Submit and track

- Keep Live Dispatch off during preparation. Use synthetic orders and a mock API for internal tests.
- When the store owner authorizes live dispatch, select the order and provider approved for the first submission. Check the cost, the provider account and the Teeinblue dispatch settings. Each order must have a single dispatch path.
- Check Teeinblue, Shopify and the provider for an existing order. Tick the reconciliation box, submit the order and confirm the provider in the dialog. Record the returned provider order ID. Monitor status and tracking on the order details page. For a partial shipment, check each package.
- If the request times out or the order needs reconciliation, look up its Warmistry reference at the provider and record the result. A second submission can create a duplicate. If you cannot establish whether the provider received the order, leave it for an administrator.
- At the start of the next shift, match new tracking numbers to their provider orders and packages. Use the file review queue, reconciliation queue and activity log for shift handover.

## Pause dispatch

An administrator sets `ENABLE_LIVE_DISPATCH=false` on the web service, waits for the configuration to take effect and checks **Connections**. Keep cron running to receive updates for existing provider orders. Arrange cancellation directly with the provider for any order it has already accepted.


## Staff access and accountability

Administrators manage roles under **Staff → Permission matrix**. Operations managers can approve, map and dispatch. Order reviewers check and approve files, propose provider changes and add notes. Designers edit artwork. Viewers can read orders and customer records. Full contact details and customer export each have their own permission. Existing staff accounts become order reviewers on first startup after this update. All staff sign in again.

For independent approval, enable **Require a different staff member** in **API connections → Dispatch controls**. Live submission then requires a different recorded approver for every open item sent to that provider. Only an administrator or an operations manager with the live dispatch grant can send a production order. Switching the dashboard to Test retains previously submitted orders and their tracking. Live submission also requires permission in the Render environment.

Open a staff profile to review distinct orders approved today, this week and this month in the store's Pacific time zone. Average approval time measures the elapsed time from placement to the employee's first recorded approval, including queue time. Tracked rework counts each order once when an approved file is returned for correction, replaced or otherwise requires review again. Provider overrides count recorded changes away from a known suggested provider. An order reviewer can propose a change without modifying its routing.

Only administrators can export an employee's filtered activity timeline as CSV. Account suspension is reversible. Revocation closes sign-in access while retaining the profile and history. Changing a role or password, suspending, revoking or signing out all devices invalidates previous sessions. Session history starts with this release. Unknown creation dates and creators appear as unrecorded.
