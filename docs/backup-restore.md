# Backup and restore

[Operations](operations.md) · [Maintenance](maintenance.md) · [Issue log](issues-and-resolutions.md)

## Choose the recovery path

| Need | Method | Critical limitation |
| --- | --- | --- |
| Upgrade, disaster recovery, server move, pre-repair checkpoint | [Full installation backup](#full-installation-backup) and [full restore](#full-restore) | SQLite covers the database. A recoverable shop also needs its service files, key, external storage and matching release. |
| Transfer approved categories through the POS | [Selected categories](#selected-categories) | Each selected category replaces a unit of data. Some items are intentionally excluded, reset or held. |
| Correct one order, customer, proposal or payment detail | Use the specific correction or [reviewed repair](payment-detail-repair.md) workflow | A whole-shop replacement can discard unrelated work and external payment evidence. |

Keep backup sets private and separate by installation. Record the shop's required recovery point, maximum downtime, backup frequency, retention policy and restore-test owner. Schedule recurring backups through the host's existing facilities. Check the most recent successful **verified** backup and off-host copy. A scheduled task alone gives no evidence of recoverability.

## Storage inventory

Record effective paths from the actual service. Include mounted directories, symbolic link destinations and external secret references. Preserve owner, mode, timestamps and the approved access boundary. The standard installer uses the following layout.

| Data | Where to look | Upgrade or recovery action |
| --- | --- | --- |
| Full business state | `POS_DB`, normally `data/pos.sqlite` | Use SQLite online backup. Includes accounts, orders, payments, staff, published content, shop settings, FSN tokens, host assignment, queues and recovery records present in that version. |
| Installation identity | `data/session.key` or effective `POS_SECRET` | Carry the exact original key for this shop. Store a protected copy separately. A newly generated key cannot open older encrypted recovery data. |
| Mail and maps | `data/smtp-password`, `data/google-keys/` and any external overrides | Preserve existing files and effective configuration. Check Places and Routes separately. |
| Printing | `data/print-archive/`, any shop `print.css` and effective `POS_PRINT_CSS` | Preserve the entire archive and any override. Default archived CSS is `archived-print.css` under `POS_PRINTS`. Verify a historical ticket and printable document. |
| Local private themes | `<resolved POS_DB>.storefront-themes/` including `installation.txt` | Keep a protected copy of all versions and approved ZIPs. See [first upgrade and recovery](operations.md#private-designs). |
| External themes and enrollment | `POS_STOREFRONT_THEME_DIR`, `POS_THEME_OPERATOR_FILE` and separate console configuration if used | Preserve directories, approved origins, host-controlled permissions and enrollment references. Keep the central signing material on its own host. |
| Gallery and uploaded images | `POS_GALLERIES`, normally `data/galleries/`, plus referenced media paths | Some records retain file paths. Preserve the original accessible paths or use a rehearsed supported transfer. Verify an old and a new image before retiring the old volume. |
| [Stripe Connect](../connect_service/README.md#standard-install-and-upgrade) | Original session key, `stripe-installation` and `stripe-onboarding` if present, shared `/etc/flower-shop-pos/stripe-connect.json` or supervisor overrides and canonical shop origin | Preserve the same identity. Back up the central service configuration and `connections.sqlite` separately on the operator host. Keep both outside shop backups. |
| Processors and terminals | `POS_CARDPOINTE_CONFIG` or `cardpointe-config` beside the key, `POS_CLOVER_CONFIG`, `stripe-test-config` and `stripe-test-readers` where used | Retain settings for the intended shop, environment and merchant. Identify any path-bound registration. Verify devices before enabling payments. |
| Deployment and integrations | systemd unit and drop-ins, protected environment files, proxy, TLS renewal, scheduled jobs, legacy FSN token files if migrating, notification configuration | Keep private copies or recoverable references. Record provider environments and active tasks without logging credentials. |
| Historical tools | Approved shop importer files in `app/src/`, their dependencies, private import ledgers, `POS_PAYMENT_REPAIR_BACKUPS` or `payment-repair-backups/` | Inventory filenames, versions and checksums. Review conflicts against new code. Preserve evidence separately. Never replace the entire new `src/` with an older tree. |
| Authentication bootstrap | Legacy `POS_HASH` if configured and initial password file during first setup only | Preserve a required legacy configuration. An established shop keeps its staff credentials in the full database. Keep a clean install's temporary password out of the restored shop. |

**Example of a versioned host.** A deployment may normally carry `session.key`, `smtp-password`, `print.css`, `google-keys/`, `print-archive/` and seven reviewed importers, plus the migrated database. Compare the actual shop to the inventory on every release. Include private theme storage on the first protected upgrade and account for galleries, gateways or other files as they are added.

## Full installation backup

1. Confirm the source path and effective version, review available space and prepare an empty directory on a protected backup volume outside the release and web root. Restrict access to the operator. Verify backup storage and the separate key escrow are accessible during recovery.
2. For a rehearsal, SQLite can capture a consistent database while it is running. For cutover, use the [write gate](operations.md#upgrade-and-cutover) first. Stop or isolate all writers before collecting the final set of database, files and totals. The SQLite operation does not synchronize external files.
3. Set `SOURCE_DB` to the absolute path of the verified existing database and `BACKUP_DB` to a new absolute filename in the private backup directory. Run the following from a trusted operator shell. This example captures committed WAL changes and publishes a verified copy without overwriting an earlier backup. It uses a local filesystem that supports hard links within the destination directory.

```sh
set -eu
umask 077
: "${SOURCE_DB:?existing shop database}" "${BACKUP_DB:?new private backup file}"
python3 - "$SOURCE_DB" "$BACKUP_DB" <<'PY'
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

source, target = map(Path, sys.argv[1:])
if not source.is_absolute() or not target.is_absolute() or not source.is_file():
    raise SystemExit("Check the absolute source and destination paths.")
if target.exists() or target.is_symlink() or not target.parent.is_dir():
    raise SystemExit("Choose a new backup filename in a private directory.")
with TemporaryDirectory(dir=target.parent) as work:
    staged = Path(work) / "checked.sqlite"
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as live:
        with closing(sqlite3.connect(staged)) as copy:
            live.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise SystemExit("Integrity check failed. Keep earlier backups.")
            if copy.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise SystemExit("Foreign key exceptions require review.")
            for table in ("orders", "customers", "payments", "catalog"):
                print(table, copy.execute("SELECT count(*) FROM " + table).fetchone()[0])
    os.chmod(staged, 0o600)
    os.link(staged, target)
print("Verified SQLite backup created.")
PY
sha256sum "$BACKUP_DB"
```

4. Capture the matching files from the [inventory](#storage-inventory) using the host's protected backup process. A live copy of only `pos.sqlite` can miss committed work in the WAL. Leave SQLite's journal, WAL and shared memory files under SQLite's control.
5. Record UTC cutoff, source revision, backup ID, component list, hashes, file sizes, key reference and operator in the private manifest. Save business control totals from the same cutoff, including order count and latest ticket, payments and refunds by tender, house account balances, customer and product counts, active locations, published design and outstanding queues. Compare with the backup. Preserve and investigate differences.
6. Store the protected set off the production volume. Confirm the transfer against the saved manifest, run a restore drill, and record the recovered cutoff and elapsed time. Retain prior known-good copies under the shop's policy. Never place a backup, key, customer export or raw log in source control or an issue.

## Full restore

Use this for the **same installation**. A copy of operational data can contain live sessions, notification endpoints, scheduled work and processor identities. Prevent all real outbound actions on a rehearsal system and isolate it from production traffic, printer mounts and credentials.

1. Identify the incident, target shop, desired cutoff and accepted recovery point. For a live recovery gate writes, stop the intended workers and preserve a fresh copy of the current state and external evidence. Record transactions after the recovery point. If the source may be compromised, preserve it separately and use a trusted recovery environment.
2. Verify hashes, revision, inventory, backups and key ownership. For disaster recovery start from the matching release. For an upgrade use the rehearsed target build. Create a separate clean installation and leave it stopped. Avoid starting its setup wizard.
3. Verify the destination is the **new** directory. Move the new install's unused placeholder database, generated key and temporary password out of the active data paths to a private holding area. If there are journal files, existing shop records, a running worker or a link to production storage, stop and resolve the discrepancy. For an external database use a new path with no prior SQLite sidecars.
4. Copy the verified snapshot to the new database path with restricted ownership. Compare its hash **before** any application opens it. Restore the matching key, files, environment and service configuration. Recheck the configured `POS_DB`, credential paths and gallery references. A rehearsal must not be able to write to production mounts.
5. Independently check the staged copy before startup. Replace `STAGED_DB` with its actual absolute path. Expected results are one `ok` integrity result and no foreign key exceptions.

```sh
python3 - "${STAGED_DB:?absolute path to staged database}" <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

path = Path(sys.argv[1]).resolve(strict=True)
with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise SystemExit("Database integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise SystemExit("Foreign key exceptions require review.")
    print("ok")
PY
```

6. Apply the [private design check](operations.md#private-designs). Start the candidate behind the gate with external workers controlled. Check startup migrations and compare controls again. Verify that existing staff sign in and the service uses the restored shop. An unexpected setup wizard is a stop signal.
7. Reconcile new business since the cutoff. Compare pending payments, reversals, website submissions, FSN transmissions, print jobs, mail and push delivery against independent records. Check the destination and original transaction before any retry. Pause on unexplained differences. Complete the [acceptance checks](operations.md#acceptance-checks).
8. Bring a single authoritative instance online. Resume approved jobs once and monitor. Keep recovery evidence and the old installation until the handoff is verified. If acceptance fails, follow [rollback](operations.md#rollback). Record the recovery point, elapsed time, actual data gap, reconciliation and sign-off.

## Selected categories

Use **Settings → Backup & restore** as an owner or administrator. Match POS versions for transfers. Use one worker during restore and prevent writes by other processes. Coordinate downtime, allow sufficient temporary disk, and check the proxy's upload limit and timeout. The application accepts ZIPs up to 1 GiB, subject to archive validation.

1. Select the required categories, choose **Download backup ZIP**, store it privately, then use **Preview backup** to verify the category list and creation time. Preview does not replace records.
2. On the receiving POS, complete its own initial setup. Preserve a full recovery point and download the categories that would be replaced. Review the impact below. Select the intended source ZIP, preview again and confirm the receiving shop.
3. Select only the intended categories. Check **Replace the selected categories** and choose **Restore selected categories**. Wait for the explicit result. A changed file needs a fresh preview. If the POS reports a busy restore, settle in-flight requests before retrying. On a timeout, confirm the result and audit trail before resubmitting.
4. Reauthenticate if needed, verify the selected controls, repair device or service bindings and record what changed. On an error retain the exact message privately. A rejected or rolled-back restore requires diagnosis. Never remove blocking payment evidence to force a retry.

| Category | Verify after replacement |
| --- | --- |
| Business and staff records | Check orders, payments, reports, account balances, events, time, deliveries and archived prints. Staff and driver sessions are cleared. Receiving account credentials and company roles remain. Users are matched by username and missing accounts may arrive inactive. Review location access. |
| Catalog and shortcuts | Compare items, identifiers, prices, reservations and shortcuts. Verify links to published products and availability. |
| Shop settings | Check tax and delivery defaults, payment types, terminal profiles and FSN environment and tokens. Terminal devices and pending print jobs are cleared. Pair each terminal again. Network access and external service credentials require separate review. |
| Branding and templates | Check the logo, contact details, print styles, proposal templates and components on a preview. |
| Galleries and images | Check several historical and recent images, captions and ordering. |
| Website and reference content | Restoring storefront content disables activation. Verify the draft and publication, design and links. Re-enable only when intended. The operator assignment and private packages are separate. |

A records restore can be blocked by unresolved or production payment evidence. The POS may mark in-flight operations uncertain, hold review messages, clear storefront codes, disable ready wire auto-send and cancel unpaid payment requests. Review each affected queue with the original provider. Check phone notifications and terminal pairing on the receiving installation. For implementation details see [backup policy](../app/backup_restore.py) and [restore controller](../app/backup_api.py).
