# POS loading-speed audit

Reviewed the signed-in Garden Gate POS on November 23, 2026 (shop time). Browsing was read-only: no orders, payments, customer records or settings were changed.

## Live observations

These are individual click-to-data-ready wall-clock observations, including browser automation overhead and network/rendering time. They are approximate diagnostics, not backend latency percentiles or controlled load tests.

| Screen | Observed load |
| --- | ---: |
| Customer profile/history | 9.0 s |
| Accounting daily review | 8.2 s |
| Customers list | 4.8 s initially; 0.8 s on repeat |
| House accounts due | 3.8 s |
| Order detail | 3.7 s |
| Take Order | 1.3 s |
| Weekly Timeclock Dashboard | 1.0 s |
| Catalog empty state | 0.7 s |
| Orders list | 0.6 s |
| Today | 0.3 s |
| Delivery board | 0.3 s |
| Delivery log | 0.3 s |

The catalog was empty. Its timing does not establish large-catalog performance. Delivery log readiness used disappearance of its loading placeholder. Register checkout, full payroll, uploads, printing and external wire-service calls were not timed. No browser network/resource timings were available, so these observations alone do not separate server, network and rendering delays.

## Causes and changes

Local profiling with synthetic records identified full `OrderLedger` construction as the dominant work. Accounting requests reconciliation and recorded activity concurrently; both previously rebuilt the entire ledger. Every additional financial report did so again. Opening one house-account ticket built a targeted ledger and then a second company-wide ledger for its balance. The customer directory retained only its most recent financial subset.

- Reuse a company financial read model across report requests while the persistent SQLite connection reports the same `PRAGMA data_version`. Serialize access to the connection to prevent duplicate concurrent builds and mixed snapshots.
- Invalidate all retained models on any external commit, connection change or database inode/path change. There is no time-based balance cache. Writes still calculate balances independently inside their existing write transactions.
- For a ticket, load its complete effective buyer account, including merged profiles, adjustments and conflicting reference siblings. An unassigned buyer still gets an unverified balance and review reason.
- Retain up to eight recent account/page financial subsets; after a company ledger has been built, reuse it for customer reads. Keep the company ledger's raw invoice evidence separate from the displayed net account balances.
- Add nonunique indexes for imported payment `source_key` and `(entity_id,payment_date DESC,id DESC)`. Query plans previously scanned the imported activity table for these receipt/history lookups. Indexes are installed on startup for existing imports and when a snapshot is imported; original evidence and duplicate rows remain intact.
- Keep role and location authorization and response projections on each request. No user-authorized response is shared across users.

Any committed write conservatively invalidates the model, including unrelated operational writes. The first full report after invalidation still performs a full build. This prioritizes current balances over speculative reuse. Each application worker has its own bounded set of cached models; monitor memory on very large archives.

## Reproducible synthetic comparison

Run `python tests/benchmark_pos_reads.py` with normal test dependencies. To compare another checkout, use `--repo /path/to/checkout`. The script creates a temporary database with 12,787 orders and 1,000 customers; it never reads a shop database. It prints elapsed times and hashes of the full response payloads.

One local, unprofiled run gave the following results. The order of screens is fixed by the script, so warm results benefit from earlier reads. These figures are not forecasts for the production server.

| Read | Before | After |
| --- | ---: | ---: |
| Customer list, cold | 0.200 s | 0.190 s |
| Large customer profile, first visit | 0.403 s | 0.292 s |
| Large profile revisited after another profile | 0.260 s | 0.025 s |
| Accounting reconciliation, first full build | 1.310 s | 0.977 s |
| Recorded activity after reconciliation | 1.101 s | 0.003 s |
| House accounts after accounting | 1.389 s | 0.106 s |
| House-account ticket, warm | 1.379 s | 0.003 s |
| House-account ticket, cold | 1.223 s | 0.172 s |

All nine response payload hashes matched between the original and optimized implementations. Separate tests cover concurrent readers, a WAL write during an active snapshot, fresh balances after payment and customer merge, database replacement, legacy statement verification, unassigned buyers, location/role restrictions and indexed evidence lookup.

## Deployment verification

After deploying, repeat the slow-screen sequence in the live POS, both on first visit and when revisiting. On a disposable demo account, post a partial house-account payment, then check the ticket, customer profile and accounts-due total immediately. Verify cancellation/refund corrections and merged accounts similarly on demo data. Production browsing in this audit did not exercise writes. Record multiple samples and server utilization before drawing conclusions about production latency or throughput.
