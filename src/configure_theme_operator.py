"""Provision a host-local theme operator. Run in the POS service environment."""
import argparse
from getpass import getpass, GetPassWarning
import json
import os
import secrets
import tempfile
import warnings

from app import theme_operator as operator


def configure(action, digests, prompt=getpass):
    origin, path, directory = operator.host_paths()
    if action not in ("init", "reset", "approve", "revoke"):
        raise ValueError("Unknown operator configuration action.")
    if not all(operator.SHA256.fullmatch(d) for d in digests):
        raise ValueError("Expected the SHA-256 of each reviewed theme ZIP.")
    if action == "init":
        if path.exists():
            raise ValueError("Already configured. Use reset to rotate this installation's password.")
        approved = set()
    else:
        current = operator.read_account()
        approved = set(current.approved)
        encoded = current.password_hash
    if action in ("approve", "revoke") and not digests:
        raise ValueError("Specify at least one reviewed ZIP digest.")
    if action in ("init", "reset"):
        password = prompt("New password for this host's theme operator: ")
        if not 14 <= len(password) <= 256 or password.isspace() or password != prompt("Confirm password: "):
            raise ValueError("Enter matching passwords of 14–256 characters.")
        encoded = operator.PASSWORDS.hash(password)
    if action == "revoke":
        approved.difference_update(digests)
    else:
        approved.update(digests)
    record = json.dumps(dict(origin=origin, directory=str(directory), password_hash=encoded, revision=secrets.token_hex(32),
                             approved=sorted(approved)), indent=2) + "\n"
    if len(record.encode()) > 65536:
        raise ValueError("Remove unused ZIP approvals before adding more.")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if directory.stat().st_mode & 0o022 or path.parent.stat().st_mode & 0o022:
        raise ValueError("Use private directories without group or public write permissions.")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
        try:
            f.write(record)
            f.flush()
            os.fsync(f.fileno())
            if action == "init":
                os.link(f.name, path)
            else:
                os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
    return origin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "reset", "approve", "revoke"])
    parser.add_argument("--sha256", action="append", default=[], help="SHA-256 of a reviewed ZIP (repeatable)")
    args = parser.parse_args()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            origin = configure(args.action, args.sha256)
    except GetPassWarning:
        parser.exit(1, "Use an interactive terminal that supports hidden password entry.\n")
    except (OSError, ValueError, EOFError) as exc:
        parser.exit(1, f"Operator configuration failed: {exc}\n")
    print(f"Updated {operator.USERNAME} for {origin}/api/operator/website. No theme or activation change.")


if __name__ == "__main__":
    main()
