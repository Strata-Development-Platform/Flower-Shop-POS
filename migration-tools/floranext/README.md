# Floranext agent migration toolkit

Follow the [batch migration procedure](batch-procedure.md) for the reusable agent assignment, incremental imports, restart records and cutover checks.

Start here when moving a florist away from Floranext. **Minimize manual verification and match every account balance exactly.** Preserve unsupported information as readable history without creating new collections from historical receipts.

| Path | Purpose |
| --- | --- |
| AGENTS.md | Required agent workflow |
| specifications/migration-specification.md | Full audit and specification revision 1.1 |
| specifications/Floranext-Data-Inventory-2026-11-20.csv | 71 data areas and source/target coverage |
| specifications/Floranext-Field-Discovery-2026-11-20.csv | 457 fields or field groups to discover |
| specifications/Floranext-Evidence-Register-2026-11-20.csv | Source references |
| specifications/tool-contract.md | Executable formats and limits |
| templates/ | Mapping examples and discovery/reconciliation worksheets |
| migrate.py | Offline Python CLI using only the standard library |

The toolkit assembles and validates private migration packages, preserves all fields in CSV/JSON/JSONL exports and original document bytes, builds an isolated history archive, exports current POS balances read-only and generates exact per-account comparisons with an exception queue.

**Operational import limitation:** the generic customer/order/receipt/opening-balance importer proposed in the specification is not implemented here. `stage` creates a portable preservation archive, not an operational POS database. A `passed` comparison proves parity of the supplied snapshots; it does not mean the toolkit changed the live POS. Use a tested operational adapter for production writes and hold unsupported areas explicitly. Never replay historical payments through ordinary checkout.

## Prepare the private package

Use Python 3.12 or newer. All commands run from the repository root. Capture/stage/reconcile require no third-party dependencies; POS balance export also needs this matching source checkout and normal POS runtime. Keep customer work outside the repository; the CLI rejects generated run/output paths inside it.

Replace `/private/customer-migration` and other example paths with actual private locations. The example count `3` must be replaced with the independently known complete source account count. Confirm currency precision, timezone and cutoff.

```sh
python migration-tools/floranext/migrate.py init /private/customer-migration \
  --tenant customer-business --instance source-shop-identifier \
  --currency USD --minor-unit-digits 2 --business-timezone America/New_York \
  --cutoff 2026-11-20T18:00:00-05:00 --expected-accounts 3

python migration-tools/floranext/migrate.py capture /private/customer-migration \
  /private/exports/customers.csv --kind customers

python migration-tools/floranext/migrate.py capture /private/customer-migration \
  /private/exports/accounts.csv --kind account_balances --complete
```

Capture prints a `file_id`. Use the balance capture's identifier below. Capture other available exports using kinds such as `orders`, `order_items`, `payments`, `products`, `proposals`, `marketing`, `settings` and `documents`. CSV/JSON/JSONL retain original fields; other files are preserved as bytes. Not every Floranext area has a verified export; record gaps using the specification's evidence labels. Redact prohibited secrets/session links before capture; the scanner is not a complete sanitizer for free text, PDFs or binary documents.

Copy `templates/balance-columns.example.json` into private storage and map its labels to actual export headers. The example is not a claim about Floranext's native columns. Require separate gross due and credit; do not invent a credit of zero or interpret a net balance as gross due. Due must include outstanding fees exactly once. Positive-only reports must be supplemented with zero and credit accounts before declaring complete coverage.

```sh
python migration-tools/floranext/migrate.py balances /private/customer-migration \
  --file-id THE_CAPTURED_BALANCE_FILE_ID --mapping /private/balance-columns.json

python migration-tools/floranext/migrate.py validate /private/customer-migration

python migration-tools/floranext/migrate.py stage /private/customer-migration \
  --output /private/customer-history.sqlite
```

Validation checks source evidence, not target parity. Staging preserves raw files, source rows and opening-balance evidence in `source_files`, `source_records` and `opening_balance_evidence`. It remains queryable without Floranext access. It does not rebuild the POS schema or supply the proposed in-app archive viewer.

## Reconcile the target

Obtain a consistent standalone target backup through the POS backup workflow and restore it into a separate private copy. It must represent the agreed cutoff without later activity. Never copy an active main SQLite file while omitting its WAL. The exporter rejects WAL/journal sidecars and uses a read-only transaction with the POS's actual OrderLedger, Receivables and store-credit logic. Unresolved balances fail rather than becoming zero.

```sh
python migration-tools/floranext/migrate.py export-pos-balances /private/customer-migration \
  --database /private/frozen-pos.sqlite --confirm-frozen-cutoff-copy --confirm-target-currency USD \
  --output /private/target-balances.json

python migration-tools/floranext/migrate.py reconcile /private/customer-migration \
  --target /private/target-balances.json --output /private/balance-comparison.json
```

Automatic matching uses only a mapped source customer ID and the POS's recorded `imported_customer_ids` crosswalk. It never assumes house-account IDs equal customer IDs. If no such mapping exists, supply an explicit private JSON crosswalk with the shape in `templates/account-crosswalk.example.json`:

```sh
python migration-tools/floranext/migrate.py reconcile /private/customer-migration \
  --target /private/target-balances.json --crosswalk /private/account-crosswalk.json \
  --output /private/balance-comparison.json
```

Reconcile the entire source/target scope. Extra or missing accounts, duplicate mappings, differing cutoff/currency, unknown balances and any monetary difference prevent a pass. The private report contains every account and an `exceptions` list. Passing accounts require no individual approval. Outputs refuse existing filenames; use a new name on each run.

## Existing operational utilities

These narrower product tools are available separately; read their `--help` and `docs/payment-detail-repair.md` before use.

| Utility | Supported use |
| --- | --- |
| src/import_receivable_balances.py | Preview source Order Number/Remaining rows for already present house invoices |
| src/import_payment_activity.py | Preview dated historical activity on existing order references |
| src/import_verified_invoice_tax.py | Preview source-backed invoice tax corrections |
| src/preview_payment_details.py | Compare receipt metadata with existing payment records |
| src/repair_payment_details.py | Narrow metadata repair under its documented guards |

Preview invoice-based balances on an isolated POS copy:

```sh
python src/import_receivable_balances.py /private/staging-pos.sqlite \
  /private/invoice-remaining.csv --as-of 2026-11-20
```

Actual apply needs a tested target adapter, appropriate authority, fresh backup and exact reconciliation. General account opening positions require product support; an archive table does not implement that support.

## Development checks

```sh
python -m unittest discover -s tests -p 'test_floranext_migration_tools.py'
python -m unittest discover -s tests -p 'test_financials.py'
python -m unittest discover -s tests -p 'test_package_clean.py'
```
