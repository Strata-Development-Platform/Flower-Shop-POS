"""Credentials and short-lived spool for Windows printing."""
from datetime import datetime, timezone
from hashlib import sha256

import json
import secrets
import time

if __package__:
    from . import order_ticket
    from . import terminal_print_profiles as profiles
else:
    import order_ticket
    import terminal_print_profiles as profiles

PAIR_TTL = 600
ONLINE_TTL = 20
QUEUE_TTL = 45
CLAIM_TTL = 120
COOKIE = "pos_print_terminal"
MAX_JOB_BYTES = 12 * 1024 * 1024

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS terminal_print_devices (
       terminal_id TEXT PRIMARY KEY REFERENCES terminal_print_profiles(terminal_id),
       pair_hash TEXT UNIQUE, pair_expires INTEGER, pending_browser_hash TEXT,
       browser_hash TEXT UNIQUE, device_hash TEXT UNIQUE,
       seen INTEGER, printers TEXT NOT NULL DEFAULT '[]')""",
    """CREATE TABLE IF NOT EXISTS terminal_print_jobs (
       id TEXT PRIMARY KEY, terminal_id TEXT NOT NULL REFERENCES terminal_print_devices(terminal_id),
       staff_id INTEGER NOT NULL, request_key TEXT NOT NULL,
       state TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL,
       body TEXT, order_receipt INTEGER, collection_receipt INTEGER, UNIQUE(terminal_id, staff_id, request_key))""",
    "CREATE INDEX IF NOT EXISTS terminal_print_jobs_expiry ON terminal_print_jobs(expires)",
)


def migrate(db):
    profiles.initialize(db)
    for statement in SCHEMA:
        db.execute(statement)
    if not any(row[1] == "order_ticket" for row in db.execute("PRAGMA table_info(terminal_print_jobs)")):
        db.execute("ALTER TABLE terminal_print_jobs ADD COLUMN order_ticket INTEGER")


def digest(value):
    return sha256(value.encode("ascii")).hexdigest()


def identity(db, secret, column):
    if not isinstance(secret, str) or not (24 <= len(secret) <= 64) or not secret.isascii():
        return None
    return db.execute(f"SELECT * FROM terminal_print_devices WHERE {column}=?", (digest(secret),)).fetchone()


def browser(db, secret):
    return identity(db, secret, "browser_hash")


def device(db, secret):
    return identity(db, secret, "device_hash")


def begin_pair(db, terminal):
    code = secrets.token_hex(16)
    cookie = secrets.token_urlsafe(32)
    db.execute("""INSERT INTO terminal_print_devices(terminal_id,pair_hash,pair_expires,pending_browser_hash)
                  VALUES(?,?,?,?) ON CONFLICT(terminal_id) DO UPDATE SET pair_hash=excluded.pair_hash,
                  pair_expires=excluded.pair_expires,pending_browser_hash=excluded.pending_browser_hash""",
               (terminal, digest(code), int(time.time()) + PAIR_TTL, digest(cookie)))
    return code, cookie


def pairing_request(db, code):
    row = identity(db, code, "pair_hash")
    if row is None or row["pair_expires"] <= time.time():
        return None
    return row


def complete_pair(db, row):
    cancel(db, row["terminal_id"], claimed=True)
    token = secrets.token_urlsafe(32)
    db.execute("""UPDATE terminal_print_devices SET device_hash=?, browser_hash=pending_browser_hash,
                  pair_hash=NULL, pair_expires=NULL, pending_browser_hash=NULL, seen=NULL, printers='[]'
                  WHERE terminal_id=?""", (digest(token), row["terminal_id"]))
    return token


def disconnect(db, terminal):
    cancel(db, terminal, claimed=True)
    db.execute("""UPDATE terminal_print_devices SET device_hash=NULL,browser_hash=NULL,pair_hash=NULL,
                  pair_expires=NULL,pending_browser_hash=NULL,seen=NULL,printers='[]' WHERE terminal_id=?""",
               (terminal,))


def online(row):
    return row is not None and row["seen"] is not None and row["seen"] > time.time() - ONLINE_TTL


def inventory(db, terminal, names):
    if not isinstance(names, list) or len(names) > 200 or any(
        not isinstance(name, str) or not name.strip() or not name.isprintable() or len(name) > 255 for name in names
    ):
        raise ValueError("Invalid printer list.")
    db.execute("UPDATE terminal_print_devices SET printers=?,seen=? WHERE terminal_id=?",
               (json.dumps(sorted(set(names), key=str.casefold)), int(time.time()), terminal))


def finish(db, job, state):
    now = int(time.time())
    db.execute("UPDATE terminal_print_jobs SET state=?,body=NULL,expires=? WHERE id=?",
               (state, now + 86400, job["id"]))
    receipt_state = {"sent": "sent", "failed": "pending", "uncertain": "uncertain"}[state]
    if job["order_receipt"] is not None:
        db.execute("UPDATE receipt_dispatches SET status=? WHERE entity_id=? AND status='sending'",
                   (receipt_state, job["order_receipt"]))
    if job["collection_receipt"] is not None:
        db.execute("UPDATE collection_receipts SET status=? WHERE collection_id=? AND status='sending'",
                   (receipt_state, job["collection_receipt"]))
    if state == "sent" and job["order_ticket"] is not None:
        order_ticket.mark_printed(db, job["order_ticket"], datetime.fromtimestamp(now, timezone.utc).isoformat())


def sweep(db):
    now = int(time.time())
    for job in db.execute("SELECT * FROM terminal_print_jobs WHERE expires<=? AND state IN ('queued','claimed')",
                          (now,)).fetchall():
        finish(db, job, "uncertain" if job["state"] == "claimed" else "failed")
    db.execute("DELETE FROM terminal_print_jobs WHERE expires<=? AND state IN ('sent','failed','uncertain')", (now,))


def cancel(db, terminal, *, claimed=False):
    for job in db.execute("SELECT * FROM terminal_print_jobs WHERE terminal_id=? AND state IN ('queued','claimed')",
                          (terminal,)).fetchall():
        if job["state"] == "queued" or claimed:
            finish(db, job, "uncertain" if job["state"] == "claimed" else "failed")


def previous(db, terminal, staff_id, key):
    return db.execute("SELECT id,state FROM terminal_print_jobs WHERE terminal_id=? AND staff_id=? AND request_key=?",
                      (terminal, staff_id, key)).fetchone()


def enqueue(db, terminal, staff_id, key, document, *, order_receipt=None, collection_receipt=None, ticket=None):
    payload = json.dumps(document, ensure_ascii=True)
    if len(payload.encode()) > MAX_JOB_BYTES:
        raise ValueError("This document is too large for direct printing. Use browser printing.")
    count = db.execute("SELECT count(*) FROM terminal_print_jobs WHERE terminal_id=? AND state IN ('queued','claimed')",
                       (terminal,)).fetchone()[0]
    if count >= 10:
        raise ValueError("This terminal has several pending jobs. Try again shortly.")
    job = secrets.token_hex(16)
    now = int(time.time())
    db.execute("""INSERT INTO terminal_print_jobs(id,terminal_id,staff_id,request_key,state,created,expires,body,
                  order_receipt,collection_receipt,order_ticket) VALUES(?,?,?,?,'queued',?,?,?,?,?,?)""",
               (job, terminal, staff_id, key, now, now + QUEUE_TTL, payload, order_receipt, collection_receipt, ticket))
    return {"id": job, "state": "queued"}


def claim(db, terminal):
    job = db.execute("""SELECT * FROM terminal_print_jobs WHERE terminal_id=? AND state='queued'
                        ORDER BY created,rowid LIMIT 1""", (terminal,)).fetchone()
    if job is None:
        return None
    db.execute("UPDATE terminal_print_jobs SET state='claimed', expires=?, body=NULL WHERE id=?",
               (int(time.time()) + CLAIM_TTL, job["id"]))
    return {"id": job["id"], **json.loads(job["body"])}
