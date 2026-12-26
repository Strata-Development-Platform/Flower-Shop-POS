# Operating Flower Shop POS

[Agent reference](../agent.md) · [Backup and restore](backup-restore.md) · [Maintenance](maintenance.md) · [Issue log](issues-and-resolutions.md)

Use this guide for one business at a time. Independent shops need separate databases, keys, files, hosts and service configurations. Locations in the same business may share one installation.

| Situation | Procedure |
| --- | --- |
| A new empty shop | [Fresh installation](#fresh-installation) |
| A new build for an existing shop | [Upgrade and cutover](#upgrade-and-cutover) |
| Transfer of an existing installation to another machine or recovery from loss | [Full restore](backup-restore.md#full-restore) |
| An administrator wants selected content from another backup | [Selected categories](backup-restore.md#selected-categories) |
| A release or migration check fails | [Rollback](#rollback) |
| A running shop needs a health check, repair or restart | [Maintenance](maintenance.md) |

## Before a change

Use the private service inventory to record the shop, timezone, public address and aliases, POS address, unit and service account, current and target revisions, upstream address, release roots, effective database path, key **path**, custom storage, expected theme ID and all writers. Include proxy routing, schedules, background workers, importers, printers, extensions and enabled integrations. Record who owns the maintenance window, customer communications and reopen decision. Keep values of secrets and customer information out of change tickets.

For existing installations compare **Administration → Settings → Running build** to the deployed release. On a native Linux host identify the actual unit and listener. Example names here and below are placeholders. Replace them with the shop's confirmed values. Run service commands as the host operator and file operations as the service account.

```sh
UNIT=flower-pos-example.service
systemctl show "$UNIT" -p ActiveState -p MainPID -p User -p WorkingDirectory -p FragmentPath
PID=$(systemctl show "$UNIT" -p MainPID --value)
test "$PID" -gt 0 && readlink -f "/proc/$PID/cwd"
ss -ltnp
```

Inspect service configuration privately. Check whether `POS_DB` redirects the launcher to storage outside the release. The generated `run-pos` honors that database override and sets `POS_SECRET`, `POS_HASH`, the initial password, SMTP, Google keys, prints and galleries relative to the installation's `data/`. A direct Uvicorn unit may set different paths. A new symlink alone leaves running workers on the old code.

## Obtain a release

1. Choose the intended full commit and confirm the **Tests** workflow and distribution build succeeded. A merge publishes a build after its checks. Each shop switches separately.
2. Obtain `flower-shop-pos.zip` from the matching [release](https://github.com/Strata-Development-Platform/Flower-Shop-POS/releases) tagged `build-<full commit SHA>`. Check the tag, the target commit and any independently supplied artifact digest. Record the downloaded digest for later comparison. The ZIP test checks archive integrity.
3. Extract to a new private directory outside the web root. The installed POS runs on Linux with Python 3.12 or newer, venv support and the [PDF libraries](clean-install.md#pdf-statements-and-emailed-documents). Check disk space for both releases, database growth, the backup set and a rehearsal. Never unpack over an installed shop.

```sh
set -eu
umask 077
: "${ZIP:?absolute path to the approved ZIP}" "${SHA:?full build commit}" "${UNPACK:?new extraction directory}"
sha256sum "$ZIP"
python3 -m zipfile -t "$ZIP"
mkdir -m 700 -- "$UNPACK"
python3 -m zipfile -e "$ZIP" "$UNPACK"
test "$(cat "$UNPACK/app/build-revision.txt")" = "$SHA"
```

For an approved source build, see the [release tools](maintenance.md#command-index). Do not claim a packaged revision when the metadata is absent. Confirm the checkout revision separately.

## Fresh installation

1. Provision a private parent directory owned by the unprivileged shop account. Set `BASE` to its absolute path. Use a new versioned installation directory. From the extracted release run the following. The installer refuses an existing target. The equivalent Python entry point is `python3 install.py "$NEW" --mode clean`.

```sh
set -eu
umask 077
: "${BASE:?shop installation parent}" "${SHA:?full build commit}" "${UNPACK:?extracted release}"
NEW="$BASE/strata-$SHA"
cd "$UNPACK"
sh ./install.sh "$NEW" --mode clean
test -x "$NEW/run-pos"
test -s "$NEW/data/pos.sqlite"
test -s "$NEW/data/session.key"
test "$(cat "$NEW/app/app/build-revision.txt")" = "$SHA"
```

2. Confirm the layout below. For an **upgrade**, stop here and continue at [upgrade and cutover](#upgrade-and-cutover). Keep the newly generated empty database and initial credentials away from live traffic.

| Path below the installation root | Purpose |
| --- | --- |
| `app/` | Released source, documentation, `src/` tools, bundled themes and `app/` Python package |
| `.venv/bin/python` | This release's interpreter and dependencies |
| `run-pos` | Generated launcher. The standard clean installation binds Uvicorn on loopback port 8000. |
| `run-stripe-connect` | Clean mode only. Start once per environment on the central operator host using the [Stripe setup guide](../connect_service/README.md#standard-install-and-upgrade). |
| `data/` | Database, per-installation key, temporary setup password and service files. See [storage inventory](backup-restore.md#storage-inventory). |

3. For a new business, configure the [service and proxy](#service-and-proxy) with access restricted to setup personnel. Use `/setup/network`, username `admin` and the temporary password from `data/initial-password` via the private channel. Choose the intended network access mode, sign in and set the permanent password. Confirm the temporary password file is gone. A returning admin uses their existing account.
4. Set shop identity, address, local time, hours, holiday closures, cutoff, delivery rules, fees and taxes. Configure locations, registers, staff roles, printers, mail, maps and the required integrations. Check each integration's selected environment. Rehearse payment and message workflows with test credentials and controlled recipients in isolation.
5. For a hosted site, verify domain routing, hosting availability, the correct [design](#private-designs), catalog, published prices, checkout locations, schedule and payment readiness. Review the saved draft. Publishing and enabling the storefront are separate steps. Verify [Web Orders](web-orders.md).
6. Complete the [acceptance checks](#acceptance-checks), take a [baseline backup](backup-restore.md#full-installation-backup) and record the verified installation. Release traffic to the intended audience.

Use `sample` for private practice. `demo` is read-only. `live-demo` creates a separate fictional shop that resets on restart and hourly. Keep both demo modes isolated from production files, secrets and integrations. See [installer flags and modes](clean-install.md#choose-a-mode) for offline wheels and connector options.

## Service and proxy

Keep an existing shop's supervisor, listener and trusted proxy configuration during upgrades. For a new single-shop systemd service the following is a starting point. Replace the account, paths, hostname and proxy IP. Each instance needs a distinct upstream. This example assumes a local HTTPS proxy and an operator-managed `current` link to exactly one versioned root.

```ini
[Unit]
Description=Flower Shop POS for one shop
After=network-online.target

[Service]
Type=simple
User=flowerpos-example
WorkingDirectory=/srv/flower-pos/example/current/app
Environment=POS_STOREFRONT_ORIGIN=https://shop.example.test
UMask=0077
ExecStart=/srv/flower-pos/example/current/run-pos --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Set the initial link to the verified root before starting the unit. Validate the unit with `systemd-analyze verify` on the host. Use `systemctl daemon-reload` after unit changes and `systemctl enable --now "$UNIT"` for a new service intended to start at boot. If the host starts Uvicorn directly, verify the intended venv, app working directory, `app.main:app`, persistent paths, enabled lifespan and proxy arguments.

Forward the original host and correct scheme. Have the trusted proxy replace untrusted forwarding headers. Keep the private upstream, data and credentials outside public access. Review body size and timeouts for uploads. Avoid caching POS, operator, preview, cart and checkout traffic. See [HTTPS configuration](clean-install.md#https-and-service-configuration) and [storefront routing](storefront.md#manual-hosting-configuration).

## Upgrade and cutover

For [managed Stripe onboarding](stripe-integration.md#managed-stripe-onboarding), carry forward the original shop session key, approved origin, `stripe-installation` if present, optional private registration and host overrides. Confirm the same account and environment under Payment Processing after cutover. Leave the existing payment routing in place.

This sequence supports a fresh `strata-<sha>` installation with SQLite carried forward. Keep a change record with the current root, new root and previous supervisor configuration. If the site uses an external persistent database, check the effective path before every launch. Rehearse on a separate copy.

1. **Prepare.** Identify pending sales, orders, refunds, payment attempts, queues and import batches. Record control totals, exceptions and active theme. Obtain the approved release, run the clean installer into a new directory and leave its service stopped. Confirm the build and package contents. Compare the [storage inventory](backup-restore.md#storage-inventory) against the deployment script.
2. **Rehearse.** Take an online backup. Restore a disposable copy with isolated credentials, no real outbound access, no shared print devices, no public routing and no live file mounts. Start the candidate on that copy. The application applies database migrations at startup. Test sign-in, a fictional sale, order routing, payment simulation, reporting, printing, web orders and the active design. Record the result and discard the rehearsal as a cutover source.
3. **Gate writes.** Put public and staff traffic into maintenance, drain active requests and resolve uncertain external operations. Pause scheduled jobs, background integrations and all importers. Stop the confirmed service using its supervisor and verify the old listener has gone. Check for additional writers. Record the cutoff time and final totals.
4. **Protect the current state.** Take a new [full backup](backup-restore.md#full-installation-backup) after the gate. Verify it. Keep the previous release, unit definition and data intact. An earlier rehearsal backup omits intervening business.
5. **Stage the final data.** Use the [full restore steps](backup-restore.md#full-restore) to populate the stopped candidate from that final backup. Carry the same shop's service files and reviewed extensions. Check file owners and mode. Remove the fresh installation's temporary setup credentials from the candidate's active paths. Confirm that the intended key and database are paired before starting any worker.
6. **Check the theme.** Perform the [private design handoff](#private-designs) if applicable. Verify the actual phase and counts. A working POS login does not verify the storefront.
7. **Switch while gated.** Point the existing supervisor at the staged root. For a versioned systemd unit change its managed path or link consistently, including WorkingDirectory, ExecStart, environment files and external mounts. Reload systemd if the unit changed. Start the intended service once. Verify the running PID, directory, listener and startup log. Do not run both versions against one writable database.
8. **Accept or roll back.** Perform the checks below. On failure, keep traffic gated and follow [rollback](#rollback). On success, reopen traffic, resume paused tasks once, account for queued work and watch the next order cycle. Record the build, backup ID, outcomes, resume time and remaining risks.

## Private designs

- The operator assignment and activation live in SQLite. Local packages and `installation.txt` live next to the resolved database in `<database filename>.storefront-themes/`. The standard path is `data/pos.sqlite.storefront-themes/`. Preserve the exact approved storefront address and private directory mode 0700.
- **First protected upgrade or a build without recovery** — carry this entire directory from the same installation with the final database and original `session.key`. A database created before recovery was available has no encrypted package copy. If the directory is missing, hold cutover and recover it from the previous release or a protected copy.
- **Builds with `app/theme_recovery.py`** — the service protects installed packages on startup and can reconstruct missing packages using a full database backup and its matching key. In the staged installation run the following as the service user with the same service origin, replacing the expected design ID. This check can create the recovery records or restore missing directories. Run it only against the staged shop.

```sh
set -eu
: "${NEW:?staged installation root}" "${DESIGN:?expected private theme ID}"
cd "$NEW/app"
test -f app/theme_recovery.py
POS_DB="$NEW/data/pos.sqlite" POS_SECRET="$NEW/data/session.key" \
  "$NEW/.venv/bin/python" -m app.theme_recovery --expect "$DESIGN"
```

Confirm the expected count and assignment. On older versions keep carrying the directory on every upgrade and verify manually. For central or external designs preserve the host-managed directory, enrollment, original origin and permissions separately. Never transfer a private design to another tenant. See [design management](storefront.md#hosting-and-design-assignment).

## Acceptance checks

Use read-only production checks unless a separate live test is authorized. Keep outbound processing controlled during rehearsal and while verifying restored queues.

| Check | Pass condition |
| --- | --- |
| Process | Correct service, one intended listener, expected working directory and full **Running build**. No migration errors or repeated restarts. |
| Data | Integrity and foreign keys pass. Order and payment counts, latest ticket, balances, open amounts, outstanding queues, locations and staff match the final baseline or documented migrations. |
| Access | Existing admin and permitted staff can sign in. No unexpected setup prompt. Correct shop, register and location restrictions. |
| Sales and delivery | Existing orders, customer history, house accounts, reports, proposals, timeclock, mobile delivery proof and an archived ticket load correctly. |
| Integrations | Intended provider, merchant and mode, FSN direction, queue states, SMTP, maps and printer pairings. No unexpected sends, device jobs or duplicate payments. |
| Website | On the real hostname verify the assigned design, actual private image and seasonal override, catalog, product, delivery, checkout availability and `/pos`. Confirm the operator selection. For a POS-only shop confirm its existing routing stays intact. |

## Rollback

- **Before reopening** — keep the gate closed. Stop the candidate, retain its logs and a private diagnostic copy. Restore the previous service configuration, previous release and its matching database, keys and files. If migrations touched a shared database, restore the pre-change backup to a fresh location. Avoid starting older code on a newly migrated database. Recheck the listener, build, totals, integrations and site.
- **After new activity** — gate again and preserve both states, including a fresh full backup of the replacement. Identify every later order, payment, refund, account posting, notification and delivery. Reconcile with external providers before selecting forward repair or a reconciled restore. A simple switch back can discard new business and replay external work.
- Record which state was restored, how data since the cutoff was accounted for, the verification, who reopened traffic and the follow-up issue. See [resolution tracking](issues-and-resolutions.md).
