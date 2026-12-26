# Agent reference for Flower Shop POS

This index works from a checkout, an extracted release or the installed application directory. In a standard installation the application directory is `<installation>/app`. Paths below are relative to it. See [project instructions](AGENTS.md).

## Pick up a task

1. Classify the target as source code, a staged release, a live shop or a demo. Confirm the requested shop and location against the service, public origin and **Running build**. Use the deployment's private inventory for real paths and unit names.
2. Find the relevant [prior issues](docs/issues-and-resolutions.md#known-issues) and the shop's private change record. Check for work already in progress, pending payments, or a paused importer before restarting anything.
3. Follow the procedure below. Preserve evidence and recovery options before making changes. If the deployed code differs from this checkout, check that version's commands and files.
4. Verify the affected workflow and an adjacent one. Record the result using the [incident template](docs/issues-and-resolutions.md#record-template). Distinguish observed behavior, unverified assumptions and the action still needed.

## Procedures and implementation

| Work | Procedure | Implementation and test references |
| --- | --- | --- |
| Fresh install, update, release, rollback | [Operations](docs/operations.md) · [Install options](docs/clean-install.md) | `install.py`, `src/init_clean.py`, `src/package_clean.py`, `src/clean_release_files.txt`, `app/build_revision.py` · `test_init_clean`, `test_package_clean` |
| SQLite, files and POS ZIP restores | [Backup and restore](docs/backup-restore.md) | `app/db_schema.py`, `app/backup_api.py`, `app/backup_restore.py`, `app/backup_schema.py`, `app/static/backup.js` · `test_backup_restore` |
| Scheduled checks, outages, configuration and operator utilities | [Maintenance](docs/maintenance.md) | `app/main.py` for startup, paths, background tasks and access · `app/network_access.py`, `app/staff.py` · `test_locations` |
| Domains, hosting, designs, seasonal images and publication | [Storefront](docs/storefront.md) · [Private design handoff](docs/operations.md#private-designs) | `app/storefront*.py`, `app/theme_*.py`, `app/static/storefront-editor.js` · `test_theme_operator`, `test_storefront_banners`, `test_storefront` |
| Search previews, sitemaps and notifications | [Search previews](docs/storefront.md#catalog-discovery-and-search-previews) · [Optional IndexNow](docs/storefront.md#optional-indexnow-notifications) | `app/storefront_pages.py`, `app/storefront_indexnow.py`, `tools/audit_storefront.py` · `test_storefront_seo` |
| Online orders, inventory and FSN | [Web Orders](docs/web-orders.md) · [Wire service](docs/fsn-capabilities.md) | `app/web_orders.py`, `app/inventory_reservations.py`, `app/fsn*.py`, `app/wire_out.py` · `test_fsn_persistence` |
| Payments, unresolved attempts and readers | [CardPointe](docs/cardpointe-integration.md) · [Clover](docs/clover-register.md) · [Stripe installation and upgrade](connect_service/README.md#standard-install-and-upgrade) · [Sandbox checkout](connect_service/README.md#sandbox-qualification) · [Managed Stripe onboarding](docs/stripe-integration.md#managed-stripe-onboarding) · [Stripe test mode](docs/stripe-integration.md#standalone-sandbox) · [Local Connect](docs/stripe-integration.md#local-connect-sandbox) | `app/gateway_*.py`, `app/cardpointe*.py`, `app/clover*.py`, `app/stripe*.py` |
| Accounts, reports, payment evidence | [Feature guide](docs/features.md) · [Payment detail repair](docs/payment-detail-repair.md) | `app/financials.py`, `app/receivables.py`, `app/reconciliation.py`, `app/payment_details.py` |
| Register, counter orders, tickets and printing | [Register](docs/retail-register.md) · [Quick tickets](docs/quick-ticket-entry.md) · [Printing](docs/terminal-printing.md) | `app/retail_register.py`, `app/order_ticket.py`, `app/terminal_print*.py` |
| Delivery, accounts, proposals, timeclock and pay periods | [Features](docs/features.md) · [Proposal components](docs/proposal-components.md) · [Payroll](docs/payroll.md) | `app/delivery_log.py`, `app/dispatch.py`, `app/proposal*.py`, `app/timeclock*.py`, `app/payroll.py` |
| Vendor transfers and reconciliation | [Migration toolkit](migration-tools/README.md) · [Floranext scope](migration-tools/floranext/AGENTS.md) | `migration-tools/floranext/` · `src/import_*.py` |
| Demonstration and sample data | [Practice guide](docs/sample-data.md) · [Demo hosting](docs/clean-install.md#interactive-demo) | `src/live_demo.py`, `app/demo*.py` · `test_live_demo` |

## Development checks

Use the source checkout for tests and GitHub workflow files. Release ZIPs contain the reviewed allow-list. Use a disposable development environment without live shop environment variables, credentials, or mounts. From the checkout root with Python 3.12 or later and the [PDF prerequisites](docs/clean-install.md#pdf-statements-and-emailed-documents) installed, run the following as appropriate.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt httpx pypdf
.venv/bin/python -m unittest discover -s tests -p 'test_operations_docs.py'
.venv/bin/python -m unittest discover -s tests -p 'test_package_clean.py'
.venv/bin/python -m unittest discover -s tests
```

For a focused run substitute the relevant test filename in the discovery pattern. For JavaScript, browser, Windows connector and distribution steps, use `.github/workflows/tests.yml` and `.github/actions/build-distribution/action.yml` in the checkout. Keep external sandbox tests isolated. Verify the exact head commit, then the merged build and release assets if publishing. See the [maintenance command index](docs/maintenance.md#command-index) for the distinction between previews and writes.
