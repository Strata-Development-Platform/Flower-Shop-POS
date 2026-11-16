"""Storage for terminal-specific print preferences.

Device authentication and print dispatch are intentionally separate. A terminal
identifier is not a credential and must not by itself authorize a print job.
"""
import json
import re
import uuid

DOCUMENT_TYPES = frozenset(("receipt", "ticket", "invoice", "statement", "report", "workorder", "proposal"))
MODES = frozenset(("standard", "configured"))


def initialize(con):
    con.execute("""CREATE TABLE IF NOT EXISTS terminal_print_profiles (
        terminal_id TEXT PRIMARY KEY, name TEXT NOT NULL,
        mode TEXT NOT NULL DEFAULT 'standard' CHECK(mode IN ('standard', 'configured')),
        printers TEXT NOT NULL DEFAULT '{}'
    )""")


def _id(value):
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid terminal identifier.") from None


def create(con, name):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise ValueError("Enter a terminal name of up to 100 characters.")
    initialize(con)
    terminal_id = str(uuid.uuid4())
    con.execute("INSERT INTO terminal_print_profiles(terminal_id,name) VALUES (?,?)", (terminal_id, name.strip()))
    return get(con, terminal_id)


def get(con, terminal_id):
    terminal_id = _id(terminal_id)
    initialize(con)
    row = con.execute("SELECT terminal_id,name,mode,printers FROM terminal_print_profiles WHERE terminal_id=?", (terminal_id,)).fetchone()
    if row is None:
        return None
    return dict(terminal_id=row[0], name=row[1], mode=row[2], printers=json.loads(row[3]))


def update(con, terminal_id, *, mode, printers):
    terminal_id = _id(terminal_id)
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("Choose standard or configured printing.")
    if not isinstance(printers, dict) or set(printers) - (DOCUMENT_TYPES | {"receipt_raw"}):
        raise ValueError("Unsupported document type.")
    if any(not isinstance(v, str) or not v.strip() or len(v) > 255 or re.search(r"[\x00-\x1f]", v) for v in printers.values()):
        raise ValueError("Invalid printer name.")
    initialize(con)
    result = con.execute("UPDATE terminal_print_profiles SET mode=?, printers=? WHERE terminal_id=?",
                         (mode, json.dumps(printers, sort_keys=True), terminal_id))
    return get(con, terminal_id) if result.rowcount else None


def list_profiles(con):
    """List profiles for administrator setup; identifiers do not grant access."""
    initialize(con)
    return [dict(terminal_id=row[0], name=row[1], mode=row[2], printers=json.loads(row[3]))
            for row in con.execute("SELECT terminal_id,name,mode,printers FROM terminal_print_profiles ORDER BY name COLLATE NOCASE, terminal_id")]


def rename(con, terminal_id, name):
    terminal_id = _id(terminal_id)
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 100:
        raise ValueError("Enter a terminal name of up to 100 characters.")
    initialize(con)
    result = con.execute("UPDATE terminal_print_profiles SET name=? WHERE terminal_id=?", (name.strip(), terminal_id))
    return get(con, terminal_id) if result.rowcount else None
