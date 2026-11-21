# Historical payment detail comparison

Production payments must never be re-posted merely to recover a date, method,
or check number. This phase provides a read-only comparison, not an importer.
It has no apply flag, no application routes, and no schema migration.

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

## Gate before a production repair

The preview is not executable SQL and is not authorization to apply rows. A
future repair needs a separate audited implementation and copy rehearsal:

- Preserve original archive evidence and add verified metadata with source
  provenance, explicit business date/date precision, actor, and before-values.
- Recheck the complete expected state under a short write transaction before
  every change. Also revalidate account mapping and source receipt uniqueness.
  Skip changed records; a fingerprint is a stale-data guard, not source proof.
- Never insert a second payment, change payment amount, invoice balance,
  receivable review, refund, store credit, or a current POS collection.
- Verify per-invoice and per-account balances plus financial control totals
  before/after. Retry must be idempotent and reversal must target only this
  repair's metadata, preserving newer sales.
- Update historical activity to use verified business dates and count each
  receipt once across allocations and existing imported report rows. Keep
  historical source activity distinguishable from receipts collected in the POS.

The gift-card backup compatibility exception accepts only the known empty
legacy reference schema. Nonempty legacy cards still fail rather than creating
invented gift-card codes or balances.
