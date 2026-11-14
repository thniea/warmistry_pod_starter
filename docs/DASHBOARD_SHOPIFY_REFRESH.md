# Dashboard Shopify refresh

The dashboard has explicit staff-only CSRF-protected POST controls for syncing up to 100 latest Shopify orders, refreshing at most 5 paid/unfulfilled orders missing or stale snapshots, and refreshing a specific order. No remote calls on GET. Shopify GraphQL queries and OAuth only; no Shopify mutations, supplier writes, notifications or dispatch. A sync updates staging; snapshot refresh is separate and FO scope is shown, not inferred. A batch stops at the first API error to avoid repeated failing calls.

Dashboard sync uses --preserve-history: if an existing order has removed lines or a conflicting fulfilled status, skip that order for manual reconciliation rather than deleting line history. The shared snapshot writer rejects an apparent regression from positive fulfillment/tracking evidence. CLI inspect_shopify_fulfillment uses the same writer. No schema migration.

The STAFF_REVIEW filter is only a candidate queue; FO_UNAVAILABLE is a permissions blocker, not proof the order is unsent. #WIT1175 was confirmed fulfilled and must not be used for production pilot. Tests use mock API responses.
The permission button queries Shopify GraphQL currentAppInstallation.accessScopes (https://shopify.dev/docs/api/admin-graphql/latest/queries/currentAppInstallation). Only shows four read capabilities; equivalent write scopes imply read. Scope grants are not proof of complete FO visibility or protected customer data access. No changes to app permissions.
