# Operational importer

Run against an offline, initialized POS staging copy using its matching application environment. Keep bundles, credentials, backups, logs and databases outside Git. Stop background workers and outbound integrations. Keep only one writer active. Follow [the migration procedure](batch-procedure.md) for acquisition and final release.

## Run from the repository root

Replace all example values, including the independently counted number of accounts. Use the same source identity and options for planning, applying and verifying. Include every zero and credit account.

```bash
tool=migration-tools/floranext/migrate.py
common=(--bundle /private/shop/bundle --package /private/shop/run
        --tenant example-shop --instance example-source
        --cutoff 2026-12-09 --expected-accounts 2)
db=/private/shop/staging.sqlite
python "$tool" import-plan "${common[@]}"
python "$tool" apply "${common[@]}" --db "$db" --apply
python "$tool" verify "${common[@]}" --db "$db" --json /private/shop/run/coverage-001.json
python "$tool" status "${common[@]}"
```

A plan inventories inputs. Database ownership, POS validation and financial checks also run during application. Omitting `--apply` previews counts. An actual apply always takes a unique SQLite backup with an adjacent JSON fingerprint and destination path. Use `--backup FILE` to specify a fresh private filename. Keep both files together.

Each committed batch saves source and destination fingerprints inside the POS copy. A retry checks those receipts even without `--resume`. Changed local rows and unmanaged identity collisions stop the run. Ambiguous source payments can use a fallback and appear in the coverage report. Resolve conflicts against original evidence. Never blindly adopt a numeric ID from an earlier migration. External progress and CSV logs describe attempts and may lag the database after interruption.

A failed run can leave earlier batches committed. Correct inputs and rerun, or restore the desired baseline. To restore, freeze all writes, check for intervening activity, preserve it separately and obtain restore authority. Rollback replaces the whole database and makes an additional safety copy. Never restore over newer sales.

```bash
python "$tool" rollback "${common[@]}" --db "$db" --backup /private/shop/run/backups/EXACT-FILENAME.sqlite
python "$tool" apply "${common[@]}" --db "$db" --apply --resume
```

Use a fresh private report filename for each verification. Follow the [coverage checklist](coverage-checklist.md) to interpret assumptions, duplicate numbers and optional inputs.

## Scope and controls

- `both` includes operational records, optional content and financial reconciliation. `orders` imports customers, orders, payments and reports. `catalog` includes the optional storefront draft. `balances` requires already imported customers and invoices. Partial scopes cannot certify a complete migration.
- Inclusive `--from-day` and `--through-day` select orders by normalized creation day and include their linked history. Customer masters, catalog, other reference data and account controls remain complete. Prepare older outstanding orders and future commitments separately before final reconciliation. Never infer a historical snapshot by changing the cutoff label.
- Supply a complete payment report for selected orders on each refresh. Resolve indistinguishable receipts with stable source IDs. For the separate dated account activity report, use `--payment-coverage START END` only with an independently complete unfiltered payment-basis export. This uses the POS snapshot writer and rejects lost, ambiguous or unlinked activity.
- Default to original invoice positions. Include zero remainders. Where only authoritative account totals exist, explicitly choose `--allow-opening-balances` and omit invoice detail. This substitutes one opening invoice per positive account after separate fees and loses historical aging. Record this limitation. A later complete invoice import retires the outstanding opening amount.
- Check every exit code. Verification covers supplied records, their mapped destination contents, database integrity and applicable financial controls. Independently compare source exports, unsupported fields and actual POS screens. Run the separate frozen-copy balance export and reconciliation in the README before release. Never waive an unmatched balance.
