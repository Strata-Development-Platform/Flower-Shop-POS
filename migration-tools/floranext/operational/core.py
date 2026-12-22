"""Shared helpers: errors, exact money/dates, schema introspection, atomic upserts."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path


class OpError(ValueError):
    """Operational importer failure with a safe, PII-light message."""


def require(condition, message):
    if not condition:
        raise OpError(message)


def card_display():
    """Use the POS allowlist and schema even when running the standalone CLI."""
    import sys

    root = str(Path(__file__).resolve().parents[3])
    if root not in sys.path:
        sys.path.insert(0, root)
    from app import card_display as module

    return module


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8", "replace"))


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def money_minor(value, scale: int) -> int:
    """Exact decimal text/integer -> minor units. Blank is not zero; caller decides."""
    require(type(value) in (str, int), "Money must be exact text/integer, never a float.")
    raw = str(value).strip()
    require(
        bool(re.fullmatch(r"-?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", raw)),
        f"Invalid exact money value: {raw[:24]!r}",
    )
    try:
        units = Decimal(raw.replace(",", "")) * (10**scale)
    except InvalidOperation as exc:  # pragma: no cover - defensive
        raise OpError("Invalid decimal money value.") from exc
    require(units == units.to_integral_value(), "Money has excess fractional precision.")
    return int(units)


_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%m/%d/%Y %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%d/%m/%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d, %Y %I:%M:%S%p",
    "%m/%d/%Y %I:%M:%S%p",
)


def canonical_day(value, tz=None):
    """Return YYYY-MM-DD for a source date, or None. Never invents a day from junk."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
        return parsed.date().isoformat()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    m = re.match(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return None


def canonical_ts(value):
    """Return an ISO-8601 timestamp (best effort) or None."""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.startswith("0000-00-00"):
        return None
    text = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat(timespec="seconds")
    except ValueError:
        return None


def table_columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}


def table_exists(db: sqlite3.Connection, table: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (table,)
        ).fetchone()
        is not None
    )


def upsert(db: sqlite3.Connection, table: str, values: dict, key_cols) -> int:
    """INSERT ... ON CONFLICT key DO UPDATE only the provided columns. Returns rows touched."""
    cols = list(values)
    require(cols, f"No columns provided for {table}.")
    keys = list(key_cols)
    set_cols = [c for c in cols if c not in keys]
    sql = f'INSERT INTO "{table}" ({", ".join(cols)}) VALUES ({", ".join("?" for _ in cols)})'
    sql += f" ON CONFLICT ({', '.join(keys)})"
    if set_cols:
        sql += " DO UPDATE SET " + ", ".join(f'"{c}"=excluded."{c}"' for c in set_cols)
    else:
        sql += " DO NOTHING"
    return db.execute(sql, [values[c] for c in cols]).rowcount


@contextmanager
def transaction(db: sqlite3.Connection):
    """Atomic unit; rollback on any exception (safe batch application)."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def open_rw(path) -> sqlite3.Connection:
    con = sqlite3.connect(Path(path), isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def open_ro(path) -> sqlite3.Connection:
    con = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA query_only=ON")
    return con


def integrity_ok(db: sqlite3.Connection) -> bool:
    return db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def foreign_keys_ok(db: sqlite3.Connection) -> bool:
    rows = db.execute("PRAGMA foreign_key_check").fetchall()
    return not rows


def backup_database(src, dest, *, verify=True) -> dict:
    """SQLite online backup API (WAL-safe), integrity checked. Never overwrites silently."""
    dest = Path(dest)
    require(not dest.exists(), f"Backup target exists: {dest.name}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(Path(src))) as source, closing(sqlite3.connect(dest)) as target:
        source.backup(target)
        require(
            target.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete",
            "Cannot make a standalone rollback copy.",
        )
        state = target.execute("PRAGMA integrity_check").fetchone()[0]
    digest = sha256_file(dest)
    require((not verify) or state == "ok", "Backup integrity check failed.")
    return {"backup": str(dest), "sha256": digest, "integrity": state}


def outside_repo(path, repo_root) -> bool:
    return not Path(path).resolve().is_relative_to(Path(repo_root).resolve())


def private_output(path, repo_root):
    require(
        outside_repo(path, repo_root),
        "Operational run/output files must live outside the repository to avoid committing PII.",
    )


def write_json(path, value, *, exclusive=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    if exclusive:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
    else:
        fd, temp = tempfile.mkstemp(prefix=".op-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
            os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def text(value):
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()
