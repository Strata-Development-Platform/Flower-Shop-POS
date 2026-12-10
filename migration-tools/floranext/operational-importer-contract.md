# Operational importer contract

The operational importer turns a captured Floranext bundle into operational
rows in a Flower Shop POS database. It shares the preservation package used by
`migrate.py` (`init`/`capture`) as source evidence, but writes ordinary POS
tables only. The preservation and reconciliation commands are unchanged.

## Commands

All commands dispatch through `migration-tools/floranext/migrate.py`.

| Command | Writes | Purpose |
| --- | --- | --- |
| `import-plan` | nothing | Count source records, batches and coverage; never opens the target |
| `apply` | only with `--apply` | Import operational rows in transactional batches |
| `verify` | nothing | Integrity, referential, count and exact balance parity gate |
| `status` | nothing | Show the durable progress ledger for a run |
| `rollback` | target database | Restore a pre-apply backup (writes a safety copy first) |
| `acquire` | new bundle | Optional, read-only, WAF-paced Floranext capture |

`apply` defaults to a preview. `--apply` performs writes. `--backup FILE` takes a
WAL-safe SQLite online backup before the first write. `--resume` skips records
whose ledger state is terminal and whose content hash still matches. `--mapping
FILE` merges a tenant mapping over `mappings/floranext-pos-defaults.json`.

## Guarantees

1. **Identity preservation.** Customers keep the source customer ID; orders keep
   the source order entity ID. The crosswalk tables (`imported_customer_ids`,
   `imported_order_ids`, `customer_order_links`) record the mapping so
   `export-pos-balances`/`reconcile` auto-match without name or amount guessing.
2. **Idempotency.** Every writer upserts by POS identity. Archive-owned child
   rows (`order_items`, `payments`) are replaced only for the order being written,
   so a re-run does not duplicate and shop-added rows survive.
3. **Batch atomicity.** Orders, payments and other areas are written in
   configurable batches (`--batch-size`, default 200). One batch is one SQLite
   transaction; a crash rolls back the in-flight batch and leaves committed
   receipts intact.
4. **Durable receipts.** Each committed batch records expected/inserted/updated/
   unchanged counts, first/last source IDs and a receipt SHA in a per-run SQLite
   ledger plus CSV mirrors. The ledger lives outside the repository.
5. **Interrupt and resume.** A re-run with `--resume` skips terminal records with
   an unchanged content hash and re-writes pending records. Because writes are
   idempotent, an interruption between a POS commit and its ledger write is safe.
6. **Exact balances.** See `field-mappings.md`. The default policy is
   `source_balance_snapshot`: each source account's outstanding control is
   carried on a synthetic opening-balance invoice, and every imported house
   invoice is reviewed so the running POS renders the same per-account due and
   credit. `verify` fails on any one-cent difference.
7. **Read-only source.** Nothing here writes to Floranext. Historical receipts are
   informational; ordinary checkout is never replayed.

## Verification gate

`verify` passes only when all of the following hold:

- `PRAGMA integrity_check` is `ok` and `PRAGMA foreign_key_check` is empty;
- observed customer, catalog, order and payment counts are at least the source
  unique counts (opening-balance invoices add to the order count);
- when account controls are present, every source account's due and credit match
  the live POS ledger (`Receivables.open_accounts` and `store_credit_entries`),
  no invoice sits unresolved, and no review-reason invoice remains.

A pass means the supplied snapshots agree; it does not by itself cut traffic
over. Cutover still needs a fresh backup, a frozen ledger check and the
operator's acceptance.

## Exit codes

`0` pass/complete, `1` verification failure (integrity/FK/parity), `2` import
error, `3` database error. `acquire` raises `2` on a source/transport fault that
needs a human (expired session, missing export link).

## Progress ledger

Each run is identified by a hash of bundle path, scope, window, tenant and
revision. The ledger stores run metadata, per-record state (`pending`,
`inserted`, `updated`, `unchanged`, `verified`, `held`, `skipped`, `error`) and
per-batch receipts. `status` prints the run row and per-area counts. The ledger
is authoritative for restart; CSV mirrors are for human audit.

## Safety rules

- Never point `apply` at the live store database without a tested staging copy,
  `--backup`, and a maintenance window.
- Never import secrets or customer data into the repository except synthetic
  fixtures in `fixtures/`.
- Keep run packages and ledgers outside the repository; `private_output` already
  rejects in-repo output for the preservation commands.
