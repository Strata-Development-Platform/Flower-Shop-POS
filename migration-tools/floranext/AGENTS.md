# Agent instructions for Floranext migrations

Follow the [batch migration procedure](batch-procedure.md) for the reusable agent assignment, incremental imports, restart records and cutover checks.

Read README.md, specifications/migration-specification.md and specifications/tool-contract.md first. Templates are not completed source evidence.

1. Minimize customer verification. Validate all accounts automatically; staff review only exceptions. Every account's gross due, unapplied credit, net balance and available fee components must match at the same cutoff with zero tolerance. Aggregate parity cannot hide individual differences. Do not invent payments, write-offs or balancing adjustments.
2. Use a new private run outside this repository. Never commit real shop records, checks, receipts, signatures, addresses, SQLite files, reports, credentials or session-bearing URLs. Shipped examples contain fictional mapping configuration only.
3. Use authorized exports and ordinary read-only source controls. There is no Floranext crawler or private API client here. Do not change source statuses, process subscriptions, send messages, charge/refund cards or relay wire orders during capture. Some print controls change flags.
4. Establish the complete source account control, actual independent account count, report definitions and agreed cutoff. Include zero and credit accounts. Never label partial pages complete or missing/blank amounts zero. Gross due must include late fees and exclude unapplied credit before mapping.
5. Preserve original fields and owned documents even when the POS has no equivalent. Historical receipts are informational by default. Customer IDs, house-account IDs, order numbers and receipt IDs are separate namespaces; names/amounts are not unique identities.
6. Run init, capture, balances, validate and stage as documented. Capture all useful exports, not just balances. Set --complete only after actual coverage checks. Clean matches do not need per-record customer approval.
7. Export target balances from a frozen standalone POS backup at the agreed cutoff with matching POS source. --confirm-frozen-cutoff-copy attests a real freeze; it cannot relabel current data as historical. WAL/journal sidecars are refused. Reconcile the complete scope; all mismatches remain blocked.
8. Staging SQLite is a preservation archive, NOT an operational POS database. Never replace the POS database with it. This toolkit does not implement generic customer/order or account-opening imports into production. Identify unsupported target import work explicitly and stop that operational step while continuing preservation.
9. Existing src/import_receivable_balances.py can preview matching Order Number/Remaining rows for already present invoices on a separate POS copy. Use complete source controls, including supported zero balances. The payment/tax/metadata utilities have separate narrower contracts. Do not bypass their checks or switch on --apply because a package parses. Actual financial apply requires its tested target adapter, authority, backup and exact reconciliation.
10. Return cutoff, actual counts, automatic passes, exception count/reasons, preserved-only areas, restoration status and operational blockers. Source validation and archive creation are not completed operational migration. Reconcile again after changes. An unmatched balance cannot be waived.

For development, run migration-tool and relevant financial/packaging tests. Use synthetic data only and preserve existing POS accounting rules.
