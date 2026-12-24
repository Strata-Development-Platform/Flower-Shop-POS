"""Shared contract between the Strata console and enrolled storefronts."""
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

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
import jwt

if __package__:
    from . import storefront_themes
else:
    import storefront_themes

USERNAME = "strata-admin"
ROOT = "/api/operator/website"
COMMAND = ROOT + "/themes"
SHA256 = re.compile(r"[a-f0-9]{64}")
COMMAND_TTL = 90
PURPOSE = "strata-storefront-theme+jwt"
RELEASE = Path(__file__).resolve().parents[1]
HEADERS = {
    "Cache-Control": "private, no-store", "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
                               "base-uri 'none'; frame-ancestors 'none'",
}


def enabled():
    # An empty or invalid configured path must never fall back to legacy credentials.
    return "POS_THEME_OPERATOR_FILE" in os.environ


def origin(value):
    host = storefront_themes._origin_host(value)
    if not host:
        raise ValueError("Use a canonical HTTPS origin without a port, path or query.")
    return "https://" + host


def private_path(variable):
    path = Path(os.environ.get(variable, ""))
    if (not path.is_absolute() or not path.name or path.resolve() != path
            or path.is_relative_to(RELEASE)):
        raise ValueError(f"Set {variable} to a real absolute path outside the release.")
    return path


def read_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_size > 65536
            or path.parent.stat().st_mode & 0o022):
        raise ValueError("Check the private operator file and directory permissions.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid theme operator configuration.")
    return data


def host_paths():
    shop = origin(os.getenv("POS_STOREFRONT_ORIGIN"))
    path = private_path("POS_THEME_OPERATOR_FILE")
    directory = private_path("POS_STOREFRONT_THEME_DIR")
    if path.is_relative_to(directory) or directory.is_relative_to(path):
        raise ValueError("Keep the enrollment file outside the theme directory.")
    return shop, path, directory


@dataclass(frozen=True)
class Enrollment:
    origin: str
    directory: Path
    issuer: str
    public_key: str
    approved: frozenset


def read_enrollment():
    if "STRATA_THEME_CONSOLE_FILE" in os.environ:
        raise ValueError("Keep the Strata console configuration off customer installations.")
    shop, path, directory = host_paths()
    data = read_file(path)
    issuer = origin(data.get("issuer"))
    if (set(data) != {"origin", "directory", "issuer", "public_key", "approved"}
            or issuer == shop or data["origin"] != shop or data["directory"] != str(directory)
            or not isinstance(data["public_key"], str) or not SHA256.fullmatch(data["public_key"])
            or not isinstance(data["approved"], list)
            or not all(isinstance(d, str) and SHA256.fullmatch(d) for d in data["approved"])
            or not directory.is_dir() or directory.stat().st_mode & 0o022):
        raise ValueError("Check this shop's theme enrollment.")
    return Enrollment(shop, directory, issuer, data["public_key"], frozenset(data["approved"]))


def sign_command(console, shop, action, body):
    if shop not in console.shops or action not in ("view", "install", "save"):
        raise ValueError("Choose an enrolled shop and theme action.")
    now = int(time.time())
    return jwt.encode({
        "iss": console.origin, "sub": USERNAME, "aud": shop, "iat": now,
        "exp": now + COMMAND_TTL, "jti": secrets.token_hex(32),
        "action": action, "sha256": sha256(body).hexdigest(),
    }, console.key, algorithm="EdDSA", headers={"typ": PURPOSE})


def verify_command(enrollment, header):
    if not header.startswith("Bearer ") or len(header) > 2048:
        raise ValueError("Missing command.")
    decoded = jwt.decode_complete(
        header[7:], Ed25519PublicKey.from_public_bytes(bytes.fromhex(enrollment.public_key)),
        algorithms=["EdDSA"], issuer=enrollment.issuer, audience=enrollment.origin, subject=USERNAME,
        options={"strict_aud": True, "require": ["iss", "sub", "aud", "iat", "exp", "jti", "action", "sha256"]})
    claims = decoded["payload"]
    if (decoded["header"].get("typ") != PURPOSE or claims["action"] not in ("view", "install", "save")
            or type(claims["exp"]) is not int or type(claims["iat"]) is not int
            or not 0 < claims["exp"] - claims["iat"] <= COMMAND_TTL
            or not isinstance(claims["sha256"], str) or not SHA256.fullmatch(claims["sha256"])
            or not SHA256.fullmatch(claims["jti"])):
        raise ValueError("Invalid command.")
    return claims


def consume_command(enrollment, claims, body):
    """Check again after an upload and claim its single use across all POS workers."""
    if (read_enrollment() != enrollment or sha256(body).hexdigest() != claims["sha256"]
            or claims["exp"] <= time.time()):
        return False
    path = enrollment.directory / ".operator-commands.sqlite"
    if path.is_symlink():
        return False
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
        now = int(time.time())
        if claims["exp"] <= now:
            return False
        db.execute("DELETE FROM commands WHERE expires<=?", (now,))
        return db.execute("INSERT OR IGNORE INTO commands VALUES(?,?)",
                          (claims["jti"], claims["exp"])).rowcount == 1
