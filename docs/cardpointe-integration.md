# CardPointe integration — development and qualification guide

**Live processing is disabled.** Saving production credentials does not activate payments. This feature branch is not merchant-qualified; do not remove the build-level activation gate until the remaining checkout, recovery, and accounting paths are implemented, reviewed, and tested.

## Implemented development paths

- Settings > Payment Processing: separate UAT and production gateway credentials, connection checks, terminal UAT credentials and register assignments, transaction inquiry/recovery, sandbox full reversal, settlement batch and processor funding reports.
- Take Order, Retail Register and House Account review: explicitly labeled sandbox hosted card entry and assigned test terminal actions; test payments never post orders, invoices, or balances.
- Durable transaction attempts and reversal evidence, atomic ledger linkage for production checkout and account collections, internal production partial checkout refund service, credential identity preservation, and backup/restore protections.
- Merchant-bound production activation policy. The build-level `CARDPOINTE_PRODUCTION_INTERFACES_READY` gate remains false. Production staff routes, terminal flows, refunds, and pickup storefront routes exist but cannot process live funds while the build gate is closed.

## Isolated UAT configuration

1. Use a separate test installation over HTTPS with synthetic customers, orders and invoices. Do not enable these tools on the live shop or a public demo.
2. Obtain the merchant's assigned UAT site (ending in `-uat`), merchant ID and API credentials from Fiserv. Configure UAT gateway credentials under Payment Processing and test the connection.
3. Enable `POS_CARDPOINTE_UAT_PREVIEW=1` for preview and inquiry. Enable `POS_CARDPOINTE_UAT_SUBMIT=1` only when ready to send sandbox payments. Enable `POS_CARDPOINTE_UAT_TERMINAL=1` only after configuring compatible UAT hardware and the merchant's terminal API key.
4. Discover terminals and assign each device to one active POS register. Use Test saved terminal to establish and release a session without a charge.
5. Use only Fiserv test cards. Review the exact server-calculated amount before submitting. If the outcome is unknown, retain the original checkout reference and use the sandbox transaction list. Do not send a new payment to resolve a lost response.
6. Test full reversals using the sandbox reversal action. Uncertain results must be verified, not resubmitted.

## Accounting and backup behavior

The POS stores provider, environment, merchant, amount, actor, transaction reference, checkout fingerprint, normalized status and ledger linkage. It does not intentionally persist raw card data, CVV, tokens or raw processor response payloads. Gateway/terminal credentials and activation records are deployment-local files with restrictive permissions; protect and back them up separately using the deployment's secret-management procedure.

Production attempts and reversals are retained to prevent duplicate charges or refunds. Generic records restore is blocked if it would overwrite existing production or unresolved gateway evidence. Restored in-flight transactions require reconciliation; never assume that restoring an earlier database reverses a processor transaction.

Settlement batch reports compare local sale/refund references and amounts to the processor's reported batch transactions. Funding reports redact bank/routing/card numbers, report processor totals and allow an operator to compare an independently observed bank deposit amount. They are read-only; neither proves bank receipt or posts accounting adjustments.

## Production qualification gates

The deployment must set `POS_CARDPOINTE_QUALIFIED_MERCHANT` and `POS_CARDPOINTE_QUALIFIED_SITE` to the exact qualified production identity, and `POS_CARDPOINTE_PRODUCTION_ALLOWED=1` to permit activation. These are not credentials and do not by themselves enable payments. The separate administrator activation record is bound to the merchant and site; the build-level interface gate also must be open. Do not set these flags or remove the build gate merely to bypass testing.

## Outstanding implementation and acceptance

- Production staff routes, hosted entry, physical terminal assignment and explicit external card recording are implemented behind the qualification gate. An authenticated staff member's unresolved production references are discovered even in a fresh browser session, and new CardPointe attempts by that staff member are blocked until the prior attempt is resolved. Storefront sessions use separate recovery and do not block staff. Recovery of an already-sent payment never sends a new card token. A pending attempt that has not begun authorization can be reviewed and submitted using its original reference. Changed or expired checkout details may require administrator review. Review interrupted transactions using the administrator production review queue. A completed payment whose response and browser reference were both lost is not included in the unresolved list; check order history before collecting again.
- New Take Order, Retail Register and House Account payments save encrypted recovery drafts in the same transaction as the initial payment reservation. The original employee at the original location and register can use the recovery action on the relevant screen; account payments additionally require the original customer. Each screen checks for a prior unresolved reference on entry and presents recovery guidance without displaying customer data. The appropriate sell or collect permission is required. Saved transactions are submitted without repopulating the form; existing legacy attempts without a draft still require exact re-entry. Explicit card-credential fields are rejected. Protect and back up the deployment's POS secret separately: restoring records without the same secret makes encrypted drafts unreadable. End-to-end provider testing remains required before enabling production.
- Administrators can review and explicitly remove encrypted checkout copies whose only payment attempt is a production decline or a posted payment with a ledger link and whose draft and final status are at least 90 days old. The retention period can be set from 90 to 3650 days for each review. The review is bound to the exact eligible set and rechecked in a write transaction; unfinished, ambiguous, orphaned and recent attempts are preserved. Cleanup is manual, audited and disabled in demo mode. Gateway attempts, payment ledger entries and backups are not deleted; removing a draft means the original checkout can no longer be automatically restored from that copy. Select a retention period appropriate for the shop and its obligations before running cleanup.
- Production checkout and House Account processor refunds integrate with the administrator workflow, including proportional fee/tax reversal. Before settlement, an administrator can review and explicitly void the entire House Account card payment across its invoice allocations; the POS reserves one processor action, verifies the void, and records all adjustments atomically. Partial refunds remain unavailable before settlement. Qualification, interrupted-response testing, and physical-merchant UAT remain required before activation.
- If a partial refund is refused because the original payment has not settled, the POS reports that no refund was sent for that request. Staff can adjust it or retry after settlement. Unverified processor outcomes instead retain the original reference and must be reconciled before a different refund is attempted.
- Pickup storefront payment uses published prices, server-calculated tax, opaque expiring quotes, a dedicated non-admin selling identity and local request limits. Public submit and inquiry requests are additionally limited to six per payment reference per 15-minute fixed window across application processes; invalid secrets do not consume the reference's allowance. A limit does not authorize retrying or imply an outcome: retain the original reference and contact the shop. This limit is supplemental and is not processor fraud screening. Storefront payment is separately gated by POS_CARDPOINTE_STOREFRONT_ALLOWED=1, POS_CARDPOINTE_STOREFRONT_STAFF, and POS_CARDPOINTE_STOREFRONT_REGISTER. Delivery and shops with configured card surcharges retain request-to-draft review. Additional card-not-present fraud controls, CVV/AVS requirements, receipt qualification and end-to-end verification are required before public activation.
- Qualify processor response schemas, token/expiry/CVV flow, merchant surcharge rules, terminal models and receipt requirements. Confirm PCI DSS scope, hosted page security and applicable Fiserv onboarding/certification.
- Test duplicate submissions, declined and partial authorizations, timeouts, interrupted posting, recovery, refund limits, concurrent sessions, authorization/CSRF, demo isolation, backup restore and settlement/funding comparisons. Run full local application and distribution tests on the exact merge candidate; perform physical device and merchant UAT before activation.

For the optional local browser regression checks, install Playwright separately and run `POS_TEST_CHROMIUM=/path/to/chromium node --test tests/test_cardpointe_browser.js`. The checks use synthetic tokens and simulated processor responses; they do not qualify a merchant or device.

## References

- https://developer.fiserv.com/product/CardPointe/docs/APIs/CardPointeGatewayAPI.md?branch=main
- https://developer.fiserv.com/product/CardPointe/docs/documentation/HostediFrameTokenizer.md?branch=active
- https://developer.fiserv.com/product/CardPointe/docs/documentation/CardPointeIntegratedTerminalDeveloperGuides.md?branch=active
- https://developer.fiserv.com/product/CardPointe/docs/documentation/CardPointeGatewayDeveloperGuides.md?branch=active
