# Executable tool contract

Toolkit 1.0.0 implements offline preparation/preservation and reconciliation from specification revision 1.1. Proposed specification interfaces are not automatically implemented commands.

## Package and capture

`init` creates a private manifest with tenant/source-instance identifiers, currency/precision, business timezone, canonical UTC cutoff, independently known source account count and a fixed policy: snapshot opening balances, informational history, exception-only review, complete account set, tolerance zero and no override. Existing directories are refused. Weakening policy causes validation failure.

`capture` writes content-addressed raw copies and records kind, SHA-256, byte length, parsed row count, time and operator-declared completeness. Same bytes/kind are idempotent; new bytes are a new capture. New account-balance captures invalidate earlier normalized balance claims. The --complete assertion requires actual source coverage checks; the tool cannot independently discover missing pages. Use a new run for a different cutoff.

CSV is UTF-8 with optional BOM, unique nonempty headings and consistent row widths. JSON is an array of objects; JSONL is one object per line. Duplicate keys and nonfinite values are rejected. Unmapped source fields are preserved. Money requires exact decimal text or integer input, normalized with Decimal into minor units. Blank amounts are not zero. Floats, currency symbols, excess precision, exponent notation and ambiguous locale formats are refused. A documented preprocessing adapter is needed for localized inputs. Each captured file is limited to 128 MiB.

The scanner rejects known credential/payment field names and recognizable session links/tokens in parsed data. It is not comprehensive redaction of binary files or arbitrary text. Source operators must remove passwords, full card data, authentication secrets and reusable tokens before capture.

## Balance formats

The column mapping needs account_id, due, credit and `due_basis: gross_due_including_late_fees`; optional customer_id and late_fees name actual source columns. Account and customer IDs remain distinct. Due and credit are separate nonnegative amounts, fees are already included in due, net is due minus credit. An absent fee component stays absent; a component available on only one side becomes an exception. Blank/omitted credit cannot become zero.

Source balances are bound to the complete captured balance file, digest and mapping in normalized/source-balances.json. Expected and observed account counts must match; duplicate IDs fail. Zero balances and an empty account set require explicit complete evidence and independent counts.

A target snapshot has schema_version, tenant_id, source_instance_key, currency, minor_unit_digits, canonical cutoff_at, coverage_complete=true, expected_accounts, nonempty evidence and accounts. Each account has text account_id and integer due_minor, credit_minor, net_minor, optional late_fees_minor and optional source_customer_ids (array of explicit imported-source customer identifiers). Booleans/floats are not money. Negative due/credit, inconsistent net, duplicate IDs and unresolved balances fail.

`export-pos-balances` uses all current POS account profiles and the actual account ledger, late-fee and store-credit models in a consistent read-only transaction. Unlinked/unknown receivables fail; source identities come only from recorded crosswalks. It cannot calculate an arbitrary historical balance from an active database. --confirm-frozen-cutoff-copy is an operator attestation to a real standalone cutoff backup, with no WAL/journal sidecars. A post-cutover subsequent-activity adapter is not implemented; do not relabel newer data as old.

## Reconciliation and archive

The current POS adapter supports two-decimal currencies only and requires `--confirm-target-currency` to match the business currency. Stored nonempty order currencies must agree. Missing stored currency requires an actual operator-confirmed business currency; the tool does not infer it from the source report. Other currency precisions need a separate target adapter.

`reconcile` requires identical tenant, instance, cutoff, currency and precision. Identity uses an explicit one-to-one mapping or unambiguous imported-source customer IDs, never names/amounts. It compares due, credit, net and available fees separately. Extra/missing accounts fail even at zero; offsetting errors cannot pass. Reports bind source-manifest and target-snapshot digests and contain all accounts, totals and exception rows. No production data is changed.

`stage` creates only a new preservation SQLite archive. Original bytes, full source rows, manifest and opening-balance evidence are retained. It validates integrity, refuses existing outputs and publishes atomically. It does not build an operational POS database, import customers/orders into production, post opening balances or replay payment events. Source validation/staging cannot establish that a live migration succeeded.

| Exit | Meaning |
| --- | --- |
| 0 | Command succeeded; only reconciliation status passed establishes supplied-snapshot parity |
| 1 | Invalid input, incomplete coverage, identity/integrity/policy error or unsupported target; no production writes |
| 2 | Comparison completed with exceptions; private report exists and completion remains blocked |

Terminal output contains summaries; detailed reports stay private. Outputs never overwrite existing files. Use new report names for each rerun and retain supporting capture evidence.
