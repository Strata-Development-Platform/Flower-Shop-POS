"""Provision one Strata theme console or enroll a POS using only its public key."""
import argparse
from getpass import getpass, GetPassWarning
import json
import os
import secrets
import tempfile
import warnings

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import theme_console as hub, theme_operator as op


def write_private(path, data, *, create):
    record = json.dumps(data, indent=2) + "\n"
    if len(record.encode()) > 65536:
        raise ValueError("Operator configuration exceeds 64 KiB.")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.parent.stat().st_mode & 0o022:
        raise ValueError("Use a private directory without group or public write permissions.")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as f:
        try:
            f.write(record)
            f.flush()
            os.fsync(f.fileno())
            if create:
                os.link(f.name, path)
            else:
                os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def configure_console(action, *, origin=None, shop=None, prompt=getpass):
    path = op.private_path("STRATA_THEME_CONSOLE_FILE")
    if "POS_THEME_OPERATOR_FILE" in os.environ:
        raise ValueError("Use a separate console service environment without POS settings.")
    if path.parent.exists() and path.parent.stat().st_mode & 0o077:
        raise ValueError("Use a dedicated private console directory with mode 0700.")
    if action == "init":
        if path.exists():
            raise ValueError("Console already configured. Use reset to change the password.")
        issuer = op.origin(origin)
        key = Ed25519PrivateKey.generate()
        shops = set()
    else:
        current = hub.read_console()
        issuer, key, encoded = current.origin, current.key, current.password_hash
        shops = set(current.shops)
    if action in ("init", "reset"):
        password = prompt("New password for the central strata-admin login: ")
        if not 14 <= len(password) <= 256 or password.isspace() or password != prompt("Confirm password: "):
            raise ValueError("Enter matching passwords of 14–256 characters.")
        encoded = hub.PASSWORDS.hash(password)
    elif action in ("add-shop", "remove-shop"):
        shop = op.origin(shop)
        if shop == issuer:
            raise ValueError("Use a dedicated console origin separate from every shop.")
        if action == "add-shop":
            shops.add(shop)
        else:
            shops.discard(shop)
    elif action != "show-key":
        raise ValueError("Unknown console action.")
    if action != "show-key":
        write_private(path, dict(origin=issuer, shops=sorted(shops), password_hash=encoded,
                                 private_key=key.private_bytes_raw().hex(), revision=secrets.token_hex(32)),
                      create=action == "init")
    return issuer, key.public_key().public_bytes_raw().hex()


def configure_shop(action, digests, *, console=None, public_key=None):
    shop, path, directory = op.host_paths()
    if "STRATA_THEME_CONSOLE_FILE" in os.environ:
        raise ValueError("Keep the central console configuration off the POS host.")
    if not all(op.SHA256.fullmatch(d) for d in digests):
        raise ValueError("Expected the lowercase SHA-256 of each reviewed theme ZIP.")
    if action == "enroll":
        if path.exists():
            raise ValueError("Already enrolled. Use approve or revoke to change package approvals.")
        issuer = op.origin(console)
        if issuer == shop or not public_key or not op.SHA256.fullmatch(public_key):
            raise ValueError("Supply the central console origin and its public verification key.")
        approved = set(digests)
    elif action in ("approve", "revoke"):
        if not digests:
            raise ValueError("Specify at least one reviewed ZIP digest.")
        current = op.read_enrollment()
        issuer, public_key = current.issuer, current.public_key
        approved = set(current.approved)
        if action == "approve":
            approved.update(digests)
        else:
            approved.difference_update(digests)
    else:
        raise ValueError("Unknown enrollment action.")
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if directory.stat().st_mode & 0o022:
        raise ValueError("Use a private theme directory without group or public write permissions.")
    write_private(path, dict(origin=shop, directory=str(directory), issuer=issuer,
                             public_key=public_key, approved=sorted(approved)), create=action == "enroll")
    return shop


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("init", help="Create the central account").add_argument("--origin", required=True)
    actions.add_parser("reset", help="Reset the central password and invalidate sessions")
    actions.add_parser("show-key", help="Display the console's public verification key")
    for action in ("add-shop", "remove-shop"):
        actions.add_parser(action).add_argument("--shop", required=True)
    for action in ("enroll", "approve", "revoke"):
        sub = actions.add_parser(action)
        if action == "enroll":
            sub.add_argument("--console", required=True)
            sub.add_argument("--public-key", required=True)
        sub.add_argument("--sha256", dest="digests", action="append", default=[],
                         required=action != "enroll", help="SHA-256 of a reviewed ZIP (repeatable)")
    args = vars(parser.parse_args())
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            if args["action"] in ("enroll", "approve", "revoke"):
                print(f"Updated enrollment for {configure_shop(**args)}. No theme or activation change.")
            else:
                issuer, public_key = configure_console(**args)
                print(f"Central sign-in: {issuer}{op.ROOT}\nPublic verification key: {public_key}")
    except GetPassWarning:
        parser.exit(1, "Use an interactive terminal that supports hidden password entry.\n")
    except (OSError, ValueError, EOFError) as exc:
        parser.exit(1, f"Operator configuration failed: {exc}\n")


if __name__ == "__main__":
    main()
