# POS maintenance

[Agent reference](../agent.md) · [Install and update](operations.md) · [Backup and restore](backup-restore.md) · [Issue log](issues-and-resolutions.md)

Use the published interface for routine work. Use the [command index](#command-index) for host utilities. A procedure below describes work to perform when it is in scope. It does not schedule jobs or grant access.

## Operating rhythm

Adjust these suggested intervals to the service agreement, recovery objectives and trading calendar. Record the last successful check and next owner in the private operations record.

| When | Work | Evidence to keep |
| --- | --- | --- |
| Opening and each shift change | Confirm POS and storefront routing, order inboxes, web and wire alerts, pending payments, printing and driver access. | Correct shop, location, date and build. Assign an owner to blocked orders. |
| Close of business | Reconcile accepted and rejected web orders, wire activity, adjustments, payments by tender, house accounts, cash and processor totals. Check undelivered orders, failed mail and stuck jobs. | Closeout reports, provider reconciliation status, unresolved exceptions and owners. |
| At the agreed backup interval and after important changes | Run a [verified backup](backup-restore.md#full-installation-backup). Check disk, inode and backup space, latest successful copy and oldest pending job. | Cutoff, hash, verification and off-host receipt. Alert on missed targets. |
| Weekly and before peak periods | Review crash loops, log growth, response times, stale jobs, failed integrations, printer health, low stock, scheduled orders, holiday closures and banner previews. | Trends and action list without customer details. |
| Monthly or on staff and hardware changes | Review access, location roles, terminal pairings, credentials due for rotation, account reports, statements, late fees, paid periods, certificates and expiration dates. | Confirmed changes and exceptions. |
| At a planned drill and before major changes | Restore an isolated copy, verify files and business totals, exercise rollback and review recovery time. | Restore result, actual data gap and updated procedures. |
| After every incident or deployment | Check the affected workflow, a neighboring workflow and each resumed integration. Track the next normal business cycle. | [Issue or deployment record](issues-and-resolutions.md#record-template) with build and verification. |

## Host service and database

**Health and diagnostics.** Confirm the shop and service using the [pre-change checks](operations.md#before-a-change). Example read-only commands follow. Inspect logs privately and redact sensitive lines before sharing. Do not paste the full unit environment into a ticket.

```sh
: "${UNIT:?confirmed systemd unit}" "${DB:?absolute shop database path}"
systemctl is-active "$UNIT"
systemctl show "$UNIT" -p MainPID -p NRestarts -p ActiveState -p SubState
journalctl -u "$UNIT" --since "30 minutes ago" --no-pager -n 100
df -h -- "$(dirname "$DB")"
df -i -- "$(dirname "$DB")"
ss -ltnp
```

- **Stop, start or restart.** Drain traffic, check active transactions and pause external writers. Use `systemctl stop "$UNIT"`, confirm the intended listener is gone, then `systemctl start "$UNIT"`. For a routine restart of the same release use `systemctl restart "$UNIT"` under the same gate. Reload systemd after unit edits. Check the PID, release, listener, logs and [acceptance criteria](operations.md#acceptance-checks). Identify any unexpected process by its supervisor before acting.
- **Not starting or wrong shop.** Keep traffic gated. Check unit paths, venv, revision, filesystem mounts, storage ownership, database and key pairing. Confirm SQLite can create sidecars and the build includes all required modules. If setup unexpectedly appears, stop and check the intended database before creating an account.
- **Proxy, DNS or certificate trouble.** Compare direct local listener health to the intended HTTPS host. Inspect host and alias routing, certificate coverage and renewal, trusted proxy IP, scheme and client forwarding, upload size and timeout. Verify `/`, `/pos` and static images. Recheck externally after correcting the proxy or certificate. Keep administrative addresses out of public links.
- **Slow screens or locked database.** Record the screen, build, elapsed time and concurrent batch activity. Separate browser, proxy and application delays. Check long-running reports, disk pressure, additional writers and incomplete restores. Reproduce on a private copy. Investigate WAL growth and readers before considering a maintenance window. Keep live journal and lock files intact.
- **Disk pressure or failed integrity check.** Limit writes if space or integrity is at risk. Preserve evidence and previous backups. Expand storage or rotate verified expendable artifacts under policy. Run the [database checks](backup-restore.md#full-restore) on an isolated copy. Use the restore procedure for damage. Avoid ad hoc schema edits, forced checkpoints, file truncation or repair attempts on the only copy.
- **Database housekeeping.** The app applies migrations on startup. Routine deployments do not require manual SQL, rebuilding indexes or compacting the database. Investigate a specific problem on a restored copy before planning an exceptional database operation. Include space, backup, downtime and rollback checks.
- **OS, Python or dependency upgrades.** Record current versions and custom components. Verify the target release on a matching host, including PDF rendering, payment libraries and device support. Rebuild a new environment from its requirements or reviewed wheelhouse. Use the gated [upgrade procedure](operations.md#upgrade-and-cutover) and retain the previous runtime.

## Background work

The normal application lifespan starts the following workers. Restoring a production database into a publicly connected test process can run real jobs even with the browser closed. Isolate rehearsals and inventory external timers as well. See [application startup](../app/main.py).

| Worker or job | When work is delayed, interrupted or duplicated |
| --- | --- |
| Terminal print cleanup | Check paired device, connector and job outcome. Confirm physical output before reprinting. |
| Timeclock location retry | Check clock entry, location permission, stored coordinates and server-side address lookup. Preserve the original punch during corrections. |
| Incoming FSN orders and outbound Wire-Out | Match the external reference and last disposition. Verify provider receipt before accepting or resending. |
| Phone notifications | Check the current staff session, device permission, installation, delivery status and correct shop. Use the per-device test with the intended device. |
| Late fees | Review the policy, exemptions, statement dates, prior assessments and balance. Resolve discrepancies before manual changes. |
| Statements, email, payment requests and review invitations | Check the recorded outcome, recipient, due date, consent, holds and provider evidence. Confirm the original attempt before resuming a send. |
| External schedules and imports | Confirm the scheduler, last checkpoint, tenant and last completed batch. Resume a single job from its verified checkpoint. |

## Settings by panel

Open **Administration → Settings**. The panels available depend on staff access and the installation. Record the previous value, save the intended change, reopen the panel and verify the affected workflow. Use an isolated checkout or a preview for any test that could send a request or create a transaction.

| Panel | Maintenance and verification |
| --- | --- |
| Shop | Confirm identity, contact details, logo, locations and availability. Compare a document preview and the intended published address. |
| Schedule | Check daily hours, order cutoff and closure dates in the shop's time zone. Verify the next available date and holiday message. |
| Notifications | Review enabled order alerts and recipients. Check browser permission, sound and background delivery on the intended device. |
| Login screen | Set automatic or fixed artwork, hemisphere and holiday behavior. Verify a signed-out page independently of the website design. See [login themes](login-themes.md). |
| Designers | Review the designer list and default. Check a new draft and an earlier ticket after changes. |
| Checkout | Check taxes, card fees, wire service fee and defaults. Preview totals with the intended fulfillment and tender. |
| Payment types | Review available tenders and custom types. Check their appearance in checkout and reports and retain historical attribution. |
| Payment processing | Verify the selected processor, environment and activation scope. Use [payment review](#payments-and-cleanup) for interrupted attempts, settlement and funding. |
| Printing | Check the terminal profile, printer assignment, paper, ticket and card layout. Print a designated test document. |
| Delivery | Check service area, ZIP and distance charges and any storefront wire-out threshold. Preview an inside and outside address. |
| Proposals | Review Flowers/Supplies, costs and contract templates. Check a sample item, totals and PDF. |
| Network & email | Review network access, service connections, mail relay and automatic receipt preferences. Check access before closing the current session. |
| Reference data | Review imported users and drivers, card-message and product shortcuts and read-only campaign history. Check gift-card activity in Accounting. |
| Backup & restore | Follow the [category procedure](backup-restore.md#selected-categories). Check the receiving shop and category impact before replacement. |
| Website | Preview the saved draft and banners. Check the public address, products, pages, publication and activation separately. |
| Payment repairs | Preview evidence and reviewed changes. Preserve the backup and verify the audit result. See [historical repair](payment-detail-repair.md). |

## Administrator workflows

| Area | Procedure and acceptance |
| --- | --- |
| Staff and access | In **Staff & locations**, verify the worker, role, location and register. Use an authorized administrator to create, reset, disable or change grants. Check access with the affected role. Review driver codes and former staff devices. Escalate a lost last administrator through the verified owner process. Preserve existing accounts and history. [Administration](features.md#staff-administration-and-integrations) |
| Store, checkout and hours | Review **Settings → Store locations**, shop contact details, availability, register assignment, operating days, cutoff, holiday closures, delivery zones, tax and fee settings. Preview the correct checkout date and location. Verify pickup and delivery in isolation. [Web Orders](web-orders.md) |
| Credential rotation | Identify the specific service, environment and dependent workers. Secure a recovery point. Use the provider or supported settings screen to change one integration at a time. Test and retire superseded credentials after verification. Treat `session.key` as installation data. Plan decryption and recovery of dependent records before changing it. |
| Website and private designs | Review hosting and assignment separately from the saved draft, publication and activation. Confirm domain, navigation, product images, prices, overrides, scheduled banners, delivery and a real image URL. For a missing package use the [private design procedure](operations.md#private-designs). Keep the previous version for rollback. Verify redirects and [public caching](storefront.md#public-asset-caching) before purging specific stale public content. [Website guide](storefront.md) |
| Catalog and stock | Check active status, SKU, variants, prices, images, collections, add-ons, inventory and reservations. Compare POS and publication after edits. Investigate an open checkout before releasing a hold. [Catalog and recurring work](features.md#customers-catalog-and-recurring-work) |
| Online orders | Review alerts, details, availability, fulfillment location, payment state and ticket linkage. Check for an existing ticket before accepting an interrupted order. Confirm refund status before retrying a rejection. [Web Orders](web-orders.md#staff-workflow) |
| FSN and Wire-Out | Verify selected environment, account and enabled state. Check inbound inbox, original florist, acceptance, delivery confirmation and order reference. For outbound ambiguity follow [FSN verification](fsn-capabilities.md#an-fsn-response-needs-verification). Keep an unresolved relay on hold until confirmed. |
| Email, statements and receipts | Verify SMTP in **Settings → Network & email**, sender, relay limits and PDF rendering. Check automatic receipt settings and the individual delivery record. Use an approved test recipient. Verify the result before resending. [Document setup](clean-install.md#pdf-statements-and-emailed-documents) |
| Maps, delivery and driver app | Verify Places for suggestions and Routes for routing, location access, active store, assigned list, delivery status, camera permission, proof photo and signature. Check a previous proof privately. [Delivery guide](features.md#delivery-and-mobile-proof) |
| Phones and timeclock | Verify HTTPS, installation, signed-in user, clock permission, location and time zone. Review corrected punches and pay-period status before closing payroll. Recheck notifications after device or domain changes. [Payroll](payroll.md) · [Phone notifications](clean-install.md#phone-notifications) |
| Printing and terminals | In **Settings → Printing**, check the profile, connector version and pairing. Test the intended printer and paper for each document. Disconnect or remove a retired terminal, pair its replacement, and check the next signed-in user. Use standard printing during connector service. [Printing](terminal-printing.md) · [Clover](clover-register.md) |
| Accounts, duplicate records and reports | Compare source identity and linked tickets before any customer merge. Verify aged balances, credits, statements, receipts, vendor invoices, write-offs and closeout by tender. Use **Accounting → Reconciliation** to document exceptions and evidence. [Customer merges](features.md#find-and-merge-duplicate-customer-accounts) · [Reporting](features.md#accounting-reports) |
| Events and proposals | Verify quantities, unit prices, component costs, photos, fees, contract, deposits and outstanding balance. Preview documents before sending. Keep source evidence for corrections. [Proposals](proposal-components.md) |
| Register and order corrections | Confirm the original location, operator, payment state and permissions. Use the supported correction or refund workflow, then compare the ticket, receipt and ledger. [Retail register](retail-register.md) · [Quick tickets](quick-ticket-entry.md) |
| Demo and practice | Use dedicated storage and credentials. Reset read-only demo data with a fresh demo database. The interactive shop resets hourly and at worker restart. Check the sample catalog and order inbox after reset. [Demo procedures](clean-install.md#interactive-demo) |

## Payments and cleanup

For [Stripe Connect](../connect_service/README.md#standard-install-and-upgrade), verify the approved origin, environment and original merchant ID after each upgrade. Check the central origin inventory and recover the original installation identity before retrying any failed verification. Review any unresolved [sandbox checkout](../connect_service/README.md#sandbox-qualification) before disconnecting.

1. Check provider, mode, merchant, location and register. Review the original attempt, refund or reversal and its ledger linkage. Keep the precise identifiers and amounts in the private case. Never include card data or credentials in an issue.
2. For an interrupted operation use the appropriate inquiry or **Production payment review**. Check the original merchant and processor disposition. A timeout or missing local ticket does not establish a decline. Avoid another charge, refund, rejection or void until the original outcome is known.
3. Follow [CardPointe recovery](cardpointe-integration.md#payment-recovery-and-acceptance-checks), [Clover recovery](clover-register.md#payment-recovery-and-rollout) or [Stripe test mode](stripe-integration.md) for the selected environment. Reconcile the ticket, linked attempt, ledger and provider totals after the action. Escalate mismatches with restricted evidence.
4. For CardPointe, use **Settlement reconciliation** to compare the processor batch with POS records. For **Processor funding reconciliation**, compare the provider's funding for the date against a separately verified deposit. Record any unresolved difference for accounting review.
5. For eligible **saved checkout copies**, use the administrator retention preview. Review its date range, count and exclusions before confirming. Keep unresolved attempts and production evidence. For sandbox cleanup, identify only the intended test records, reconcile the provider's test activity and use supported cleanup controls. Confirm real orders and account totals are unchanged.
6. For historical metadata use the [preview, repair and reversal guide](payment-detail-repair.md). Keep the verified original, approved plan digest, backup and audit actor together. A payment metadata repair does not authorize a new payment.

## Command index

Run application modules from the installed `app/` directory using `../.venv/bin/python -m MODULE --help` or the reviewed checkout with its own interpreter. Use the exact build's help for argument order and options. Keep evidence, databases, reports and output files in private paths. Rehearse writes on isolated copies. The release manifest controls which tools ship.

| Entry point | Purpose and safeguards |
| --- | --- |
| `install.sh` or `install.py` | Install into a new directory. Modes and optional wheels or Windows connector are in [clean installation](clean-install.md). |
| `src.package_clean` | Build a new allowed-files ZIP from the checkout. Supply `--build-revision` with the reviewed full SHA and `--print-connector` when required. Test extraction and a sample install. |
| `src.init_clean` | Create a new SQLite file. Optional `--sample` or `--demo` is for isolated use. Never use for an upgrade. |
| `src.live_demo` | Supervise the interactive demo. Use the dedicated launcher. `src.demo_catalog`, `src.demo_history` and `src.sample_data` supply fixtures. |
| `app.stage_print_connector` | Validate and stage a verified Windows installer in a prepared build. Check the combined printing and Clover bundle. [Build instructions](terminal-printing.md#build-and-deploy-to-a-test-pos) |
| `src.validate_storefront_theme` | Check a reviewed package against representative routes. Run it in an isolated process with the approved origin. |
| `src.manage_storefront_theme` | Host-controlled `install` or `rollback` in a specified `--root`. Check the assignment separately. [Package operations](storefront.md#installing-and-rolling-back-reviewed-themes) |
| `src.storefront_design_manager` | Local design manager for a host-controlled theme root. [Graphical manager](storefront.md#local-graphical-design-manager) |
| `src.configure_theme_operator` | Central console `init`, `reset`, `show-key`, `add-shop` and `remove-shop`. Shop `enroll`, `approve` and `revoke` manage approved package hashes. [Enrollment and access](storefront.md#optional-central-strata-theme-deployment) |
| `app.theme_recovery` where installed | Protect existing local designs or restore missing copies. `--expect` checks the design before cutover. [Deployment procedure](operations.md#private-designs) |
| `tools/audit_storefront.py` in the checkout | Read-only public storefront audit of the intended origin with optional aliases, expected paths and earlier report. [Public audit](storefront.md#public-search-regression-audit) |
| `src.import_payment_activity` | Database, CSV and inclusive report range via `--from` and `--through`. Preview by default. Verify counts, dates and totals before `--apply`. |
| `src.import_receivable_balances` | Database, verified balance CSV and `--as-of`. Preview first. Reconcile each account before and after `--apply`. |
| `src.import_verified_invoice_tax` | Database and verified house-account charge CSV. Preview first. `--apply` saves reviewed evidence. |
| `src.preview_payment_details` | Compare database and evidence without applying changes. Preserve the private output for review. |
| `src.repair_payment_details` | `preview` produces a plan. `apply` needs the reviewed digest, a new backup and actor. `reverse` needs the repair key, a new backup and actor. [Command guide](payment-detail-repair.md#operator-command) |
| `migration-tools/floranext/migrate.py` | [Migration workflow](../migration-tools/floranext/README.md) for `init`, `capture`, `balances`, `validate`, `stage`, `export-pos-balances` and `reconcile`. Advanced acquisition and operational import commands require the matching operational toolkit from the checkout. |
| `migration-tools/floranext/proposal_components_export.py` | Build a private component export from a captured folder with `--shop`. Verify quantities and variations. [Component guide](proposal-components.md#repeat-a-read-only-floranext-capture) |

For custom importers, inventory the exact files and version before every update. Follow the [vendor instructions](../migration-tools/floranext/AGENTS.md), use a frozen source cutoff, save the prior checkpoint, preview the next batch, check duplicates and reconcile every affected balance. Record the stop or resume point. A script that offers no preview needs an isolated rehearsal.

## Retirement

When retiring an old release, verify the new service has no remaining database, image, credential, importer or print paths in the old root. Confirm restore evidence and the agreed rollback period before any deletion. For a shop closure, coordinate the final order and payment cutoff, preserve required records and backups, disable scheduled work and storefront intake, stop the correct service and revoke only that shop's credentials and device access. Remove routing after confirming the intended replacement or closure page. Record ownership of the retained data and remaining obligations.
