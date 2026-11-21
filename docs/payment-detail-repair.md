# Historical payment detail comparison

Production payments must never be re-posted merely to recover a date, method,
or check number. The comparison command remains read-only. A separate operator
command can apply and reverse a reviewed metadata link with a fresh backup.
There are no application write routes or startup migrations for this feature.

1. Download a Business and staff records backup through administrator Settings.
   Validate its ZIP members and restore it into a new isolated database using
   the normal backup restore implementation. Check database integrity, foreign
   keys, and record counts. Never restore the test copy over a running shop.
2. Capture authorized source receipt views and their complete invoice allocations.
   Preserve native receipt IDs when visible. An evidence hash is a provenance
   checksum, not proof of a unique source transaction. A missing native receipt
   ID always requires manual source review. Keep all evidence, backups and
   output private and outside the source repository.
3. Run `python -m src.preview_payment_details COPY.sqlite evidence.json`.
   The database is opened in SQLite read-only and query-only modes. Output
   explicitly covers selected records only; it says nothing about uncaptured
   dates or historical completeness. Repeat runs do not change the database.
4. Review confident candidates separately from missing or conflicting payments.
   Native receipt identity, verified imported customer mapping, an unambiguous
   invoice reference, one existing archive payment, and an exact allocation
   amount are required. POS payments, refunds, cancellations, multi-invoice
   receipts, split tenders and ambiguous archive captures require reconciliation.

Example evidence (fictional):

```json
{
  "format": "floranext-payment-evidence-v1",
  "coverage": "selected-records",
  "payments": [{
    "source_event_id": "receipt-123",
    "account_source_id": "50",
    "customer_source_id": "75",
    "paid_on": "2026-11-17",
    "amount": "100.00",
    "method": "Check",
    "check_number": "0077",
    "evidence_reference": "Authorized receipt view; no session URLs or credentials",
    "allocations": [{"order_reference": "1001 (House Account)", "amount": "100.00"}]
  }]
}
```

Dates must be actual payment dates. Do not invent a receipt timestamp or convert
a date-only source field into midnight UTC. Unknown native receipt IDs use
`null`. Check numbers remain text to preserve leading zeroes. Do not invent
account IDs or use customer names as identity.
House-account profile IDs and customer IDs are different namespaces. Include
`customer_source_id` only when actually verified in the source; a profile ID
cannot stand in for it. Missing customer mapping always requires review.
The preview also matches existing imported payment-report evidence; existing
dated receipt activity must be linked rather than imported a second time.

## Reviewed metadata repair

The separate `src.repair_payment_details` command only links one existing
archived payment to one existing dated source-report row. It never changes
either record, creates receipts, or substitutes a payment date for an invoice
date. Metadata lives in `payment_detail_repairs` with its reviewed plan,
provenance, original-record fingerprint, operator, timestamp and reversal state.
Business-record backups include this table. Old backups remain supported.

When source IDs are unavailable, an operator may explicitly verify a complete
source statement containing exactly one payment and one paid invoice. Record
the actual source account-profile ID and invoice reference, check every page,
and compare amount, method, date and check reference. This is a manual review,
not a confident automated match or a fabricated customer-ID mapping. A supplied
but conflicting source customer ID cannot be waived. Multiple payments/invoices,
missing report rows, duplicate captures, refunds and financial conflicts remain
blocked. Review JSON (fictional):

```json
{
  "mode": "single-receipt-statement",
  "source_account_id": "50",
  "order_reference": "1001 (House Account)",
  "payment_rows": 1,
  "paid_invoice_rows": 1,
  "all_pages_checked": true,
  "note": "Compared the entire authorized source statement and its sole payment and sole paid invoice. Amount, date, method and check reference match."
}
```

Run commands from the reviewed source checkout on the POS host. Rehearse on
an isolated database first. Keep plans, evidence, review notes and backups private.
Use new backup filenames; the command refuses to overwrite an existing backup.

```bash
python -m src.repair_payment_details preview COPY.sqlite evidence.json review.json > plan.json
python -m src.repair_payment_details apply COPY.sqlite plan.json --reviewed-sha256 REVIEWED_PLAN_DIGEST --backup new-before-repair.sqlite --actor OPERATOR
python -m src.repair_payment_details reverse COPY.sqlite REPAIR_KEY --backup new-before-reversal.sqlite --actor OPERATOR
```

Read and review `plan.json` before applying. Pass the printed `reviewed_sha256`
value explicitly; it is the digest of the embedded plan. Apply/reverse first
create and validate a consistent SQLite backup. Each one-record change takes
a short write transaction, revalidates the reviewed source state, and verifies
an identical financial-record digest before commit. A busy database aborts
rather than waiting indefinitely. Repeat apply/reverse calls do not duplicate
metadata or audit events. Retrying an already reversed plan cannot reactivate it.
The reversal disables only that repair and preserves newer POS writes.

Order history shows the verified business date, method and check number while
retaining the original captured payment note. Imported activity, its payment
record printout and account ledger show the recovered check reference on the
existing receipt. These are display changes; accounting totals and existing
receipt counts remain unchanged. No imported receipts are added to current POS
register collections. A changed source report/payment hides stale metadata.

## Production gate

The automated preview is not executable SQL and is not authorization to apply
rows. Before any production invocation:

- Review the captured evidence and exact plan; preserve original archive
  evidence and the verified metadata provenance.
- Recheck the complete expected state under a short write transaction before
  every change. Also revalidate account mapping and source receipt uniqueness.
  Skip changed records; a fingerprint is a stale-data guard, not source proof.
- Never insert a second payment, change payment amount, invoice balance,
  receivable review, refund, store credit, or a current POS collection.
- Verify per-invoice and per-account balances plus financial control totals
  before/after. Retry must be idempotent and reversal must target only this
  repair's metadata, preserving newer sales.
- Verify the imported activity and order-history display against the source.
  Historical source activity remains distinct from receipts collected in the POS.

The gift-card backup compatibility exception accepts only the known empty
legacy reference schema. Nonempty legacy cards still fail rather than creating
invented gift-card codes or balances.
