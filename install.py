#!/usr/bin/env python3
"""Install a new Flower Shop POS instance from the clean source package."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import venv

from app import build_revision
from app.stage_print_connector import FILENAME, stage
from src.package_clean import release_paths

ROOT = Path(__file__).resolve().parent

CONNECT_RUNNER = '''#!/bin/sh
set -eu
umask 077
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cd "$root/app"
exec "$root/.venv/bin/python" -m uvicorn connect_service.service:create_app --factory --host 127.0.0.1 --port 8421 --proxy-headers --forwarded-allow-ips 127.0.0.1 --no-access-log
'''

LIVE_DEMO_RUNNER = '''#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cd "$root/app"
exec "$root/.venv/bin/python" -m src.live_demo "$@"
'''

RUNNER = '''#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cd "$root/app"
export POS_DB="${{POS_DB:-$root/data/pos.sqlite}}"
export POS_SECRET="$root/data/session.key"
export POS_HASH="$root/data/owner.hash"
export POS_INITIAL_PASSWORD_FILE="$root/data/initial-password"
export POS_SMTP_PASSWORD_FILE="$root/data/smtp-password"
export POS_GOOGLE_KEYS_DIR="$root/data/google-keys"
export POS_PRINTS="$root/data/print-archive"
export POS_GALLERIES="$root/data/galleries"
export POS_DEMO={demo}
exec "$root/.venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 "$@"
'''


def install(target, mode, wheelhouse=None, print_connector=None):
    target = target.expanduser().resolve()
    paths = release_paths(ROOT)
    target.mkdir(mode=0o700)
    try:
        code, data = target / "app", target / "data"
        data.mkdir(mode=0o700)
        for path in paths:
            file = code / path
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, file)
        (code / "install.sh").chmod(0o755)
        if revision := build_revision.packaged(ROOT / "app"):
            (code / "app" / build_revision.FILENAME).write_text(revision + "\n", encoding="ascii")
        bundled_connector = ROOT / "app" / "downloads" / FILENAME
        if print_connector is not None or bundled_connector.is_file():
            stage(print_connector if print_connector is not None else bundled_connector, code / "app")
        venv.EnvBuilder(with_pip=True).create(target / ".venv")
        python = target / ".venv" / "bin" / "python"
        pip_options = ["--no-index", "--find-links", str(wheelhouse.resolve())] if wheelhouse else []
        subprocess.run([str(python), "-m", "pip", "install", *pip_options, "-r", "requirements.txt"],
                       cwd=code, check=True)
        subprocess.run([str(python), "-m", "pip", "check"], cwd=code, check=True)
        subprocess.run([str(python), "-c", "from app.print_documents import pdf_bytes; pdf_bytes('<html><body>PDF ready</body></html>')"],
                       cwd=code, check=True)
        runner = target / "run-pos"
        if mode == "live-demo":
            runner.write_text(LIVE_DEMO_RUNNER, encoding="utf-8")
        else:
            args = [] if mode == "clean" else ["--" + mode]
            subprocess.run([str(python), "-m", "src.init_clean", str(data / "pos.sqlite"), *args], cwd=code, check=True)
            for name in ("session.key", *(() if mode == "demo" else ("initial-password",))):
                with open(data / name, "x", encoding="utf-8", opener=private_open) as f:
                    f.write(secrets.token_urlsafe(32) + "\n")
            runner.write_text(RUNNER.format(demo=int(mode == "demo")), encoding="utf-8")
        runner.chmod(0o700)
        if mode == "clean":
            subprocess.run([str(python), "-c", "from connect_service.service import create_app"],
                           cwd=code, check=True)
            connect_runner = target / "run-stripe-connect"
            connect_runner.write_text(CONNECT_RUNNER, encoding="utf-8")
            connect_runner.chmod(0o700)
    except BaseException:
        shutil.rmtree(target)
        raise
    return target


def private_open(path, flags):
    return os.open(path, flags, 0o600)


def main():
    parser = argparse.ArgumentParser(prog="install.sh", description=__doc__)
    parser.add_argument("directory", type=Path, help="New installation directory. Its parent must exist.")
    parser.add_argument("--mode", choices=["clean", "sample", "demo", "live-demo"], default="clean")
    parser.add_argument("--wheelhouse", type=Path, help="Install offline from a directory of Python wheels")
    parser.add_argument("--print-connector", type=Path, help="Stage the Windows connector ZIP for the admin download")
    args = parser.parse_args()
    if sys.version_info < (3, 12) or sys.platform != "linux":
        parser.error("Use Python 3.12 or newer on Linux for the POS server.")
    target = install(args.directory, args.mode, args.wheelhouse, args.print_connector)
    print(f"Installed in {target}")
    print(f"Start the POS with: {target / 'run-pos'}")
    if args.mode == "clean":
        print(f"Stripe Connect included. For platform setup see {target / 'app/connect_service/README.md'}")
    if args.mode == "live-demo":
        print("Run behind HTTPS. The storefront opens at / and the demo POS at /pos. Data resets hourly and on restart.")
    elif args.mode != "demo":
        print(f"Initial admin password file: {target / 'data' / 'initial-password'}")
        print("Open /setup/network, then sign in as admin.")
    else:
        print("Run behind HTTPS and open /login to enter the read-only demo.")


if __name__ == "__main__":
    main()
