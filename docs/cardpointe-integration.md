# CardPointe integration (foundation only)

Disabled by default. The transport module is not wired to checkout and must not be exposed as a public endpoint. Existing offline credit card behavior is unchanged.

## Required next stages

1. Confirm merchant-specific UAT and production site identifiers, token format, inquiry paths (including optional settlement parameter), response schemas and supported terminal models against Fiserv documentation. Test with provisioned UAT credentials, never production credentials or real cards.
2. Add provider-neutral payment attempt persistence with unique attempt/order reference, server-calculated integer cents, merchant/environment binding, actor, checkout context, status, retrieval reference, and unique ledger linkage. Commit pending attempt before outbound request. Prevent concurrent submissions and never retry an uncertain authorization without reconciliation. Persist only allowlisted non-sensitive response fields. Do not persist tokens, raw card data, CVV, credentials or raw request/response bodies.
3. Add admin-only configuration under Settings > Payment Processing. Use server-side secret storage, explicit UAT/production selection, credential testing, per-channel enablement and audit changes. No arbitrary outbound hosts. Disable real processing in demo.
4. Hosted iFrame Tokenizer: validate exact message origin and frame source, use approved CSP, ephemeral token, supported expiry/CVV flow per Fiserv, CSRF protections and anti-carding controls for storefront. Never collect raw PAN in POS.
5. Integrate Take Order, retail register, quick entry, house account collections, outstanding invoices, storefront and proposals via existing ledger services. Verify approved response, amount, merchant, capture status and unique reference before posting. Handle partial approval explicitly; do not mark full invoice paid. Recover approved-but-unposted attempts exactly once after crash. Offline recording remains explicit, never an automatic fallback.
6. Integrated Terminal API: provision approved terminals, workstation assignment, session locking, cancellation, uncertain outcome reconciliation. Validate device-specific capabilities.
7. Refund/void: admin authorization, original provider/merchant linkage, inquiry of settlement status and remaining refundable balance; persist attempt before sending; verify result before posting reversal. Never delete original transaction evidence. Reconcile batches and funding to existing reports.
8. Tests: mocked declines, partial approval, duplicate submission, timeout, crash recovery, malformed response, refund limits, concurrent checkout, permissions, demo isolation, backup/restore and ledger invariants. UAT acceptance and Fiserv onboarding/certification as applicable before production.

The initial transport is intentionally isolated. Token validation is provisional until confirmed with UAT; it is not a substitute for hosted tokenization. Responses are internal only and must be sanitized by the future payment service. No live calls are performed by unit tests.

References:
- https://developer.fiserv.com/product/CardPointe/docs/APIs/CardPointeGatewayAPI.md?branch=main
- https://developer.fiserv.com/product/CardPointe/docs/documentation/HostediFrameTokenizer.md?branch=active
- https://developer.fiserv.com/product/CardPointe/docs/documentation/CardPointeIntegratedTerminalDeveloperGuides.md?branch=active
