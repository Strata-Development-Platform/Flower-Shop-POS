"""Optional, host-provisioned login for the storefront operator only."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

if __package__:
    from . import storefront_themes
else:
    import storefront_themes

USERNAME = "strata-admin"
COOKIE = "__Host-pos-theme-operator"
LIFETIME = 15 * 60
SHA256 = re.compile(r"[a-f0-9]{64}")
PASSWORDS = PasswordHasher()


def enabled():
    # An invalid or empty configured path must never fall back to the shared credential.
    return "POS_THEME_OPERATOR_FILE" in os.environ


def host_paths():
    host = storefront_themes._origin_host(os.getenv("POS_STOREFRONT_ORIGIN"))
    path = Path(os.environ.get("POS_THEME_OPERATOR_FILE", ""))
    directory = Path(os.environ.get("POS_STOREFRONT_THEME_DIR", ""))
    release = Path(__file__).resolve().parents[1]
    if not host:
        raise ValueError("Set POS_STOREFRONT_ORIGIN to the canonical HTTPS origin.")
    if (not path.is_absolute() or not directory.is_absolute() or not path.name
            or path.resolve() != path or directory.resolve() != directory
            or path.is_relative_to(release) or directory.is_relative_to(release)
            or path.is_relative_to(directory) or directory.is_relative_to(path)):
        raise ValueError("Use separate absolute operator file and theme directory paths outside the release.")
    return "https://" + host, path, directory


@dataclass(frozen=True, repr=False)
class Account:
    origin: str
    directory: Path
    password_hash: str
    approved: frozenset
    revision: str

    def accepts(self, username, password):
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            return False
        try:
            return PASSWORDS.verify(self.password_hash, password) and username == USERNAME
        except (InvalidHashError, VerificationError):
            return False


def read_account():
    origin, path, directory = host_paths()
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 64 * 1024
            or path.parent.stat().st_mode & 0o022
            or not directory.is_dir() or directory.stat().st_mode & 0o022):
        raise ValueError("Check the private operator file and theme directory permissions.")
    config = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(config, dict) or config.get("origin") != origin
            or config.get("directory") != str(directory)
            or not isinstance(config.get("password_hash"), str)
            or not config["password_hash"].startswith("$argon2id$")
            or not isinstance(config.get("revision"), str) or not SHA256.fullmatch(config["revision"])
            or not isinstance(config.get("approved"), list)
            or not all(isinstance(d, str) and SHA256.fullmatch(d) for d in config["approved"])):
        raise ValueError("The operator configuration does not match this installation.")
    return Account(origin, directory, config["password_hash"], frozenset(config["approved"]), config["revision"])


def session_db(account):
    # Share sessions between workers on this host, separate from POS data and backups.
    path = account.directory / ".operator-sessions.sqlite"
    if path.is_symlink():
        raise ValueError("Invalid operator session store.")
    return sqlite3.connect(path)


def start_session(account, previous=None):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(session_db(account)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions(id BLOB PRIMARY KEY, expires INTEGER, revision TEXT)")
        db.execute("DELETE FROM sessions WHERE expires<=? OR revision<>? OR id=?",
                   (now, account.revision, sha256((previous or "").encode()).digest()))
        db.execute("INSERT INTO sessions VALUES(?,?,?)", (sha256(token.encode()).digest(), now+LIFETIME, account.revision))
    return token


def valid_session(account, token):
    if not token or not (account.directory / ".operator-sessions.sqlite").is_file():
        return False
    with closing(session_db(account)) as db:
        return db.execute("SELECT 1 FROM sessions WHERE id=? AND expires>? AND revision=?",
                          (sha256(token.encode()).digest(), int(time.time()), account.revision)).fetchone() is not None


def end_session(account, token):
    with closing(session_db(account)) as db, db:
        db.execute("DELETE FROM sessions WHERE id=?", (sha256(token.encode()).digest(),))
