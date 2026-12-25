# Flower Shop POS

Flower Shop POS is a browser-based sales and operations application for florists, maintained by Strata Development Platform. It covers taking orders, production, delivery, events, customer accounts, accounting, printing, and staff timekeeping.

## Operate a shop

| Task | Start here |
| --- | --- |
| Launch a new shop or upgrade a running one | [Fresh installation](docs/operations.md#fresh-installation) · [Upgrade and cutover](docs/operations.md#upgrade-and-cutover) · [Rollback](docs/operations.md#rollback) |
| Protect or recover data | [Full backup](docs/backup-restore.md#full-installation-backup) · [Full restore](docs/backup-restore.md#full-restore) · [Selected categories](docs/backup-restore.md#selected-categories) |
| Operate, troubleshoot or retire a shop | [Maintenance procedures and command index](docs/maintenance.md) |
| Record an issue, its resolution and verification | [Issue log and reusable template](docs/issues-and-resolutions.md) |
| Pick up an agent task | [Agent reference](agent.md) · [Project instructions](AGENTS.md) |

## Install

Download `flower-shop-pos.zip` from the matching build in [GitHub Releases](https://github.com/Strata-Development-Platform/Flower-Shop-POS/releases), extract it, and install on Linux with Python 3.12 or newer:

```sh
./install.sh ~/flower-shop-practice --mode sample
~/flower-shop-practice/run-pos
```

From the server itself, open `http://127.0.0.1:8000/setup/network`. Use the temporary admin password noted by the installer. Choose `--mode clean` for an empty business or `--mode demo` for a separate, read-only HTTPS demo. Use [`--mode live-demo`](docs/clean-install.md#interactive-demo) on a dedicated demo host for a published fictional shop at `/`, a working POS at `/pos` and automatic hourly resets.

- [Installation, deployment, backup, and recovery](docs/clean-install.md)
- [Feature and workflow guide](docs/features.md)
- [Practice scenarios and sample records](docs/sample-data.md)
- [Clover Mini USB installation, pairing, register assignment and sandbox test](docs/clover-register.md#connect-a-clover-mini-by-usb)
- [Windows register installer for printing and Clover USB](app/downloads/Flower-Shop-POS-Print-Connector.zip)
- [Windows printing and supported paper formats](docs/terminal-printing.md)
- [Agent migration tools and Floranext specifications](migration-tools/README.md)

One installation serves one business with one or more locations. For independent businesses, give each its own installation and database.

## Development

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt httpx
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m src.package_clean . /tmp/flower-shop-pos.zip
```

Card and other tenders are recorded in the POS after the amount is handled externally. See the feature guide for integration limits and the differences between practice and public demo modes.

See [Payroll and timecard history](docs/payroll.md) for setup and processing.
