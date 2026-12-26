# Install Flower Shop POS

For the complete procedure, use the [operations guide](operations.md), [backup and restore guide](backup-restore.md) and [maintenance index](maintenance.md). Record findings in the [issue log](issues-and-resolutions.md).

## Requirements

Use Linux with Python 3.12 or newer, the Python `venv` module, and an unprivileged service account. The installer keeps application files and persistent data in separate directories. Use a private server volume with regular backups. Use HTTPS for operational deployments, and always use HTTPS for the mobile Delivery Log, terminal pairing, and public demo.

The standard clean install bundles [Stripe Connect](../connect_service/README.md#standard-install-and-upgrade) and its Python dependencies. Approved shop owners can choose **Connect with Stripe** without configuring a host file under **Shop Settings → Payment Processing → Stripe**. Retain the original session key and supervisor settings on upgrade. The installer leaves payment processing unchanged.

## Choose a mode

| Mode | Intended use | Initial contents |
| --- | --- | --- |
| `clean` | A new shop | Empty business records and one temporary owner password |
| `sample` | Private training and evaluation | Fictional records and a temporary owner password. Staff can practice changing records. |
| `demo` | A public walkthrough | Fictional records and short read-only visitor sessions. Administration and operational writes are disabled. |
| `live-demo` | A shared interactive demo | A disposable shop with a published website, local practice orders and an hourly reset. |

### Install and start

Download and extract `flower-shop-pos.zip` from the matching [GitHub Release](https://github.com/Strata-Development-Platform/Flower-Shop-POS/releases). From the extracted directory, run:

```sh
./install.sh /srv/flower-pos/practice --mode sample
/srv/flower-pos/practice/run-pos
```

If your ZIP extractor drops executable permissions, run `sh ./install.sh /srv/flower-pos/practice --mode sample`.

The installation destination must be new and its parent must exist. The installer creates a virtual environment, installs the pinned dependencies, initializes SQLite, and creates a private session key. For offline installation, pass `--wheelhouse /path/to/wheels` with the matching dependencies for your server. Both a Git checkout and the release ZIP include the combined Windows print and Clover USB installer for **Settings → Printing**. To add it to a source-only install or supply a specific build, pass `--print-connector /path/to/Flower-Shop-POS-Print-Connector.zip`. For a repeatable restart, run the same `run-pos` command against the same volume.

In clean or sample mode, open `/setup/network`. Use `admin` and the temporary password in `data/initial-password`. Choose the network mode, sign in, and set your permanent password. The app removes the temporary password file after rotation. Use HTTP only on the intended local network during private testing.

### HTTPS and service configuration

`run-pos` listens on loopback by default. Run it through your service supervisor and have an HTTPS reverse proxy forward requests to the private upstream. Append `--proxy-headers --forwarded-allow-ips=127.0.0.1` only when the proxy actually connects from that address. If it uses a different address, trust that specific address. Strip client-supplied forwarding headers at the proxy, set the forwarded scheme and client address there, and set request size and connection limits at the edge. Keep the database, gallery files, settings secrets, and original print storage outside the web root.

For both public modes, use a dedicated hostname, service account and storage. Deny outbound connections and provide no shop credentials, archives, or printer mounts.

In the read-only `demo`, quick-start is the **Open demo** button on `/login`. To reset, generate a new `--demo` database under a new filename, stop the service, switch the active file, and restart. Visitors receive new sessions, and the fictional dates update based on the new seed.

### Interactive demo

Install a separate instance from a clean release. Set the public origin to the HTTPS address of the demo host.

```sh
./install.sh /srv/flower-pos/bellflower --mode live-demo
POS_STOREFRONT_ORIGIN=https://demo-shop.stratadevplatform.com /srv/flower-pos/bellflower/run-pos
```

Point the demo hostname at this service through the HTTPS proxy. Verify `/`, `/pos`, a fictional checkout, and both order inboxes. The installer does not change any service or timer. If the old demo has a host restart timer, leave it attached to the old service and avoid scheduling a second reset for the new one.

The launcher owns a single worker. It creates a private temporary shop on startup and replaces it every hour. A restart also starts a fresh hour. Visitors share changes until the next reset. Expect a brief interruption during rotation. Sessions expire, old checkout submissions are refused, and the next page load clears the old cart. The launcher ignores inherited `POS_DB`, gateway credentials, notification settings and session keys. The worker requires a database marked for this mode. Keep the live-demo launcher separate from customer installations.

See [the Bellflower walkthrough](sample-data.md#interactive-shop) for the catalog, order history and simulated order schedule.

## Existing installations and recovery

Owners and administrators can use **Settings → Backup & restore** to download a ZIP of selected POS data and customizations. Select the categories you want, then click **Download backup ZIP**. Store ZIPs in a protected location because they may contain customer, payment, and staff records.

To restore, sign into the receiving installation as an administrator, choose the ZIP, and click **Preview backup**. Select the categories to replace and confirm the replacement. Each selected category is replaced as a unit, and a failed restore rolls back. Download the current categories before replacing them. For a move to a new server, use the same POS version on both servers and finish the new server's initial setup before importing.

Restoring business records signs staff out and preserves sign-in credentials and company roles already on the receiving POS. Staff from another installation are matched by username or added as inactive accounts that an administrator can set up. Restoring shop settings copies printer profiles and saved FSN tokens and account names. Pair printers again on each Windows terminal. Network access mode, staff password hashes, sessions, SMTP passwords, Google API keys, and the Windows installer ZIP are managed separately. Use a single POS worker during a restore and ensure the reverse proxy allows the ZIP size you intend to upload, up to 1 GiB.

Use SQLite's online backup operation, which includes committed WAL changes. For example, save a backup at a new private path by opening `data/pos.sqlite` with SQLite and running `.backup '/private/backups/pos-YYYY-MM-DD.sqlite'`. Store a separate protected backup of the session key, credential files, configuration and uploaded assets. Check that `PRAGMA integrity_check;` returns `ok` on the backup.

### Import Garden Gate shop data

Install in `clean` mode and complete first sign-in. In Garden Gate, choose **Flower Shop POS product** in the backup screen or use its SQLite export command to create the migration ZIP. Open **Settings → Backup & restore** in the receiving POS, preview the ZIP, and choose which categories to replace. Business records keep linked orders, customers, payments, fees, staff references, and archived originals together.

Sign back in with the receiving administrator's password. Review order counts, closeout totals, house-account balances, and original documents before going live. New staff identities start inactive. Set up staff access, integration credentials, and terminal pairing on the receiving installation. Store the migration ZIP in a protected location.

### Upgrade an existing installation

Follow the [upgrade and cutover procedure](operations.md#upgrade-and-cutover). The POS applies additive schema updates on first use. Saved FSN tokens, account names, selected environment, enabled state and alert preferences live in the database, with separate tokens for Development and Production. The launcher respects an explicitly configured absolute `POS_DB` path. Saving a verified token also saves its environment. Older databases with a missing environment setting can recover it at startup. Make any legacy token files available for the first migration. Verify the active environment before enabling integrations.

The installer refuses to overwrite an existing directory. Keep each independent shop in its own installation.

After the upgrade, open **Administration → Settings** and compare **Running build** with the intended Git commit. GitHub Actions packages carry the commit automatically. For a direct checkout or container build without packaged metadata, set `POS_BUILD_REVISION` to the full commit SHA when starting the service for that release.

### Private theme cutover check

For a new versioned directory, finish the gated SQLite backup and restore it to the staged installation. Carry over the **same shop's** session key (`data/session.key`) before starting the new process. Keep the old release and data for rollback. Use the same HTTPS origin and service account throughout.

**First upgrade from a build without recovery** — also copy the entire `data/pos.sqlite.storefront-themes/` directory from the same installation, preserving `installation.txt`, ownership and mode 0700. For a custom database path, append `.storefront-themes` to its filename. The check below and normal startup both protect all installed local designs. If the directory is already missing, retrieve it from the previous installation or a protected backup first.

**Later upgrades** — the full SQLite backup and matching session key suffice for local theme recovery. Keep carrying over the shop's other data files as usual. The selectable ZIP exports under Settings omit private themes. Centrally enrolled and host-managed themes continue to require their own persistent directories and enrollment files.

Run from the staged installation directory under the service account with its storefront environment. Replace `studio` with the expected private design ID. Use absolute file paths for custom installations.

```sh
cd app
POS_DB="$PWD/../data/pos.sqlite" POS_SECRET="$PWD/../data/session.key" \
  ../.venv/bin/python -m app.theme_recovery --expect studio
```

With `--expect`, the check confirms the assignment and renders sample pages with that design. Stop the cutover on a nonzero exit, a different assignment or a missing design. Check the reported count, then start the service behind the maintenance gate. Confirm the expected design on the operator page and verify the homepage, a theme image and a product page before reopening traffic. Keep each installation's key and private files separate from every other shop.

### Prevent repeat deployment warnings

1. Before touching the running shop, run `python3 -m unittest discover -s tests -p test_package_clean.py` in the source checkout with the test dependencies installed. This starts the extracted application against a disposable database. Fix missing files in `src/clean_release_files.txt` in the repository and rebuild. Keep private records and credentials out of the manifest.
2. Identify the production supervisor, service, listener and current release before switching. On Linux, use `ss -ltnp` to identify listeners and `readlink -f /proc/PID/cwd` to check a process directory. Changing a symlink leaves already loaded Python code running.
3. During the upgrade window, stop the identified service through its supervisor. Verify its old listener is gone before starting the replacement. If another process owns the port, identify its supervisor first. Avoid blanket process kills. Start the intended release once and check the new process directory, **Running build**, sign-in and the Web Orders screen through the production URL.
4. Prefer in-process tests. For a temporary HTTP server, use a disposable database and isolated secrets, bind to loopback, record its PID and arrange teardown on success, failure and interruption. Verify the test listener is gone. Never identify a disposable instance by port alone.
5. Report previously reviewed reconciliation differences separately from new deployment failures. Record source, date, amount, evidence and owner. Reopen an exception when the evidence changes. Check credentials for the selected processor and environment only.

## Clean package and printing

From a reviewed checkout, run `python3 -m src.package_clean . /tmp/flower-shop-pos.zip`. The explicit source list omits private archives, runtime databases and credentials. After a successful test run and sample install on `main`, GitHub Actions publishes both ZIPs in a build prerelease tagged with the full commit SHA. Run the **Tests** workflow on `main` to retry publishing a build. See [Windows terminal printing](terminal-printing.md) to build and stage the optional Windows installer.

## Phone notifications

Serve the POS over HTTPS. No separate push service account or manually generated key is needed. The POS generates its Web Push signing key and saves it, device subscriptions and a retry outbox in the persistent shop database. Keep that database across releases. Push uses outbound HTTPS to Google FCM, Mozilla, Apple or Microsoft browser push endpoints. No extra inbound port is needed. The root service worker handles notifications and does not cache signed-in pages or business data.

Phone subscriptions are tied to the current staff session and rechecked before sending. They are not transferred through category backups. After restoring settings or moving to a different domain, open the phone app and enable notifications again. Full database backups contain private signing keys and device endpoints and must remain private. Use the per-device test button after deployment, including a test while the app is backgrounded. iPhones require installation on the Home Screen before notification permission can be requested.

## PDF statements and emailed documents

Install the PDF text/layout libraries on the POS server before installing or upgrading. On Debian or Ubuntu, run `sudo apt-get install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core`, then install the release’s Python requirements. The installer verifies actual PDF rendering before completing. Python dependencies include WeasyPrint 70.

Statements, account ledgers and paid invoices share their print document with the formatted email body and PDF attachment. Save PDF links download the same printable content. Emails embed the shop logo, preserve customer addresses and item/payment details, and keep paid-on dates. PDF creation runs after preview confirmation, outside the database write transaction. If a document PDF cannot be created, that customer’s email is not sent.
