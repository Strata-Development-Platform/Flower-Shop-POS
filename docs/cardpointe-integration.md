# CardPointe integration — development and qualification guide

**Live processing is disabled.** Saving production credentials does not activate payments. This feature branch is not merchant-qualified; do not remove the build-level activation gate until the remaining checkout, recovery, and accounting paths are implemented, reviewed, and tested.

## Implemented development paths

- Settings > Payment Processing: separate UAT and production gateway credentials, connection checks, terminal UAT credentials and register assignments, transaction inquiry/recovery, sandbox full reversal, settlement batch and processor funding reports.
- Take Order, Retail Register and House Account review: explicitly labeled sandbox hosted card entry and assigned test terminal actions; test payments never post orders, invoices, or balances.
- Durable transaction attempts and reversal evidence, atomic ledger linkage for production checkout and account collections, internal production partial checkout refund service, credential identity preservation, and backup/restore protections.
- Merchant-bound production activation policy. The build-level `CARDPOINTE_PRODUCTION_INTERFACES_READY` gate remains false. No public production payment or refund route is enabled.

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

- Finish public-but-authenticated production staff checkout routes and their hosted card-entry UI, production terminal configuration and card-present processing, and explicit external card recording policy. Preserve the original reference after an interrupted payment, including browser reload and approved-but-unposted recovery.
- Finish production refund integration with native administrator workflow and multi-invoice collection adjustments, including partial/full principal and fee/tax reversals. Ensure an order removal cannot bypass verified refunds.
- Finish storefront checkout using authoritative published prices, delivery/tax confirmation, anti-carding controls, public payment authorization and exactly-once order posting. Preserve existing request-to-draft workflow until this is available.
- Qualify processor response schemas, token/expiry/CVV flow, merchant surcharge rules, terminal models and receipt requirements. Confirm PCI DSS scope, hosted page security and applicable Fiserv onboarding/certification.
- Test duplicate submissions, declined and partial authorizations, timeouts, interrupted posting, recovery, refund limits, concurrent sessions, authorization/CSRF, demo isolation, backup restore and settlement/funding comparisons. Run full CI and distribution tests on the exact merge candidate; perform physical device and merchant UAT before activation.

## References

- https://developer.fiserv.com/product/CardPointe/docs/APIs/CardPointeGatewayAPI.md?branch=main
- https://developer.fiserv.com/product/CardPointe/docs/documentation/HostediFrameTokenizer.md?branch=active
- https://developer.fiserv.com/product/CardPointe/docs/documentation/CardPointeIntegratedTerminalDeveloperGuides.md?branch=active
- https://developer.fiserv.com/product/CardPointe/docs/documentation/CardPointeGatewayDeveloperGuides.md?branch=active
