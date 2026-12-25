"""Keep authenticated copies of locally installed designs across POS releases.

Only the service's installation key can open a copy. Neither a shop backup
nor a database copied to another installation can enroll that installation.
"""
import argparse
from contextlib import closing
import hmac
from io import BytesIO
import logging
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZipInfo

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if __package__:
    from . import demo, storefront, storefront_themes as themes, theme_upload
else:
    import demo, storefront, storefront_themes as themes, theme_upload


LOG = logging.getLogger(__name__)
# Stored (uncompressed) entries plus headers for up to 180 validated paths.
MAX_COPY = theme_upload.MAX_EXPANDED + 128 * 1024
SCHEMA = """CREATE TABLE IF NOT EXISTS storefront_theme_recovery(
    design TEXT PRIMARY KEY, sealed BLOB NOT NULL)"""
ERRORS = (OSError, ValueError, TypeError, sqlite3.Error, BadZipFile, InvalidTag, RecursionError)


def cipher(secret):
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Private theme recovery requires the installation's persistent key.")
    return AESGCM(hmac.digest(secret, b"flowershop-pos/private-themes/v1", "sha256"))


def snapshot(root, key):
    """Only include the installed, manifest-declared files, never arbitrary neighbors."""
    origin = themes.local_origin(root)
    if not origin or (root / key).is_symlink():
        raise ValueError("Missing private theme site pin.")
    package = themes.Theme(root / key, key, local_installation=origin)
    names = {"theme.json", *package.templates.values(), *package.styles, *package.assets}
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.comment = origin.encode("ascii")
        for name in sorted(names):
            data = themes.read_file(root / key, name, themes.MAX_ASSET if name in package.assets else themes.MAX_TEXT)
            if buf.tell() + len(data) > MAX_COPY:
                raise ValueError("Private design exceeds the recovery limit.")
            archive.writestr(ZipInfo(key + "/" + name), data)
    with ZipFile(buf) as archive:
        if theme_upload.check_archive(archive, origin) != key or len(buf.getvalue()) > MAX_COPY:
            raise ValueError("Invalid installed design.")
    return buf.getvalue()


def check_database(db, root):
    database = Path(db.execute("PRAGMA database_list").fetchone()[2]).resolve()
    if database.with_name(database.name + ".storefront-themes") != root:
        raise ValueError("Private theme storage does not match the POS database.")


def protect(db, secret, root, key):
    check_database(db, root)
    contents = snapshot(root, key)
    nonce = os.urandom(12)
    sealed = nonce + cipher(secret).encrypt(nonce, contents, key.encode("ascii"))
    db.execute(SCHEMA)
    db.execute("INSERT INTO storefront_theme_recovery(design, sealed) VALUES (?,?)", (key, sealed))


def unseal(db, secret, key):
    row = db.execute("""SELECT sealed FROM storefront_theme_recovery
                     WHERE design=? AND typeof(sealed)='blob' AND length(sealed) BETWEEN 28 AND ?""",
                     (key, MAX_COPY + 28)).fetchone()
    if not row:
        raise ValueError("Invalid private theme recovery copy.")
    sealed = row[0]
    return cipher(secret).decrypt(sealed[:12], sealed[12:], key.encode("ascii"))


def recover(root, key, contents):
    with ZipFile(BytesIO(contents)) as archive:
        origin = archive.comment.decode("ascii")
        if not themes._origin_host(origin) or theme_upload.check_archive(archive, origin) != key:
            raise ValueError("Invalid private design or approved site.")
        with theme_upload.local_destination(root, origin, key) as folder:
            with TemporaryDirectory(prefix=".theme-recovery-", dir=folder) as temp:
                source = Path(temp) / key
                theme_upload.unpack(archive, source)
                theme_upload.install_directory(folder, origin, source)


def synchronize(db, secret):
    """Adopt old installs and restore missing packages before serving traffic."""
    root = themes.local_root()
    if not root or demo.marked(db):
        return 0
    check_database(db, root)
    saved = set()
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='storefront_theme_recovery'").fetchone():
        saved = {r[0] for r in db.execute("SELECT design FROM storefront_theme_recovery")}
    installed = {p.name for p in root.iterdir() if themes.ID.fullmatch(p.name)} if root.exists() else set()
    assigned = storefront.design_key(db)
    designs = saved | installed
    failed = False
    for key in sorted(designs, key=lambda k: k != assigned):
        try:
            if not isinstance(key, str) or len(key) > 80 or not themes.ID.fullmatch(key):
                raise ValueError("Invalid private design ID.")
            if key not in installed:
                recover(root, key, unseal(db, secret, key))
                LOG.info("Recovered a private storefront theme for this installation.")
            elif key not in saved:
                with db:
                    protect(db, secret, root, key)
            elif snapshot(root, key) != unseal(db, secret, key):
                # Never replace a changed package or the last known good copy.
                raise ValueError("Private theme no longer matches its recovery copy.")
        except ERRORS:
            failed = True
    if failed:
        raise ValueError("Check private theme storage, the approved site and this installation's key.")
    if assigned not in {"garden", "atelier"} and assigned not in themes.BUNDLED:
        active = themes.load(assigned)
        if assigned in designs and active.root != root / assigned:
            raise ValueError("The host and private theme directories have conflicting designs.")
    return len(designs)


def startup(pos):
    pos.THEME_RECOVERY_WARNING = False
    try:
        with closing(pos.get_rw()) as db:
            synchronize(db, pos.SECRET)
    except ERRORS:
        # An operator can repair a failed migration without losing access to the POS.
        pos.THEME_RECOVERY_WARNING = True
        LOG.error("Private theme check failed. Keep the previous release data and check the operator page.")


def main():
    # The page validator modifies its process environment. Use it only in this CLI.
    from src.validate_storefront_theme import validate

    parser = argparse.ArgumentParser(description="Protect or recover this installation's private themes before cutover.")
    parser.add_argument("--expect", help="Require this assigned private design to be protected and loadable.")
    args = parser.parse_args()
    try:
        root = themes.local_root()
        if not os.environ.get("POS_SECRET") or not root:
            parser.error("Set POS_DB and POS_SECRET to this installation's persistent files.")
        path = Path(os.environ["POS_DB"]).resolve(strict=True)
        secret = Path(os.environ["POS_SECRET"]).read_bytes()
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
            if args.expect and storefront.design_key(db) != args.expect:
                parser.error("The assigned design differs from the expected design. Stop the update.")
            count = synchronize(db, secret)
            if args.expect:
                if not count or not db.execute(
                        "SELECT 1 FROM storefront_theme_recovery WHERE design=?", (args.expect,)).fetchone():
                    parser.error("Expected private design is not protected and assigned. Stop the update.")
                os.environ["POS_STOREFRONT_ORIGIN"] = themes.local_origin(root)
                validate(root / args.expect)
    except ERRORS:
        parser.error("Private theme check failed. Check the previous installation's data, key and approved address.")
    print(f"Private themes protected: {count}")


if __name__ == "__main__":
    main()
