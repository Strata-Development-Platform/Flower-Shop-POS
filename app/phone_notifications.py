"""Opt-in Web Push for authenticated POS sessions, with a durable retry outbox."""
import asyncio
import base64
from contextlib import closing
import json
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse
from pywebpush import webpush, WebPushException
import requests
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import fsn, staff
    from .request_payloads import json_object
else:
    import fsn, staff
    from request_payloads import json_object

KEY_SCHEMA = """CREATE TABLE IF NOT EXISTS phone_push_keys (
    id INTEGER PRIMARY KEY CHECK(id=1), private_key TEXT NOT NULL,
    public_key TEXT NOT NULL, subject TEXT NOT NULL)"""


def migrate(db):
    db.execute(KEY_SCHEMA)
    db.execute("""CREATE TABLE IF NOT EXISTS phone_push_subscriptions (
        endpoint TEXT PRIMARY KEY, subscription TEXT NOT NULL,
        session_digest TEXT NOT NULL REFERENCES staff_sessions(digest) ON DELETE CASCADE,
        created INTEGER NOT NULL, tested_at INTEGER NOT NULL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS phone_push_outbox (
        event_key TEXT NOT NULL, endpoint TEXT NOT NULL REFERENCES phone_push_subscriptions(endpoint) ON DELETE CASCADE,
        kind TEXT NOT NULL, environment TEXT, order_id TEXT, revision INTEGER, entity_id INTEGER,
        location_id INTEGER, payload TEXT NOT NULL, created INTEGER NOT NULL,
        retry_at INTEGER NOT NULL DEFAULT 0, lease TEXT, lease_until INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(event_key,endpoint))""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_phone_push_due ON phone_push_outbox(retry_at,lease_until)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_phone_push_session ON phone_push_subscriptions(session_digest)")


def b64(value):
    return base64.urlsafe_b64encode(value).decode().rstrip("=")


def decode(value):
    if not isinstance(value, str) or len(value) > 150:
        raise ValueError("Invalid notification subscription.")
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid notification subscription.") from exc


def valid_subscription(body):
    value = body.get("subscription")
    if not isinstance(value, dict):
        raise ValueError("Enable browser notifications on this device first.")
    endpoint, keys = value.get("endpoint"), value.get("keys")
    if not isinstance(endpoint, str) or len(endpoint) > 2048 or not isinstance(keys, dict):
        raise ValueError("Invalid notification subscription.")
    parsed = urlsplit(endpoint)
    host = parsed.hostname or ""
    allowed = (host == "fcm.googleapis.com" or host == "updates.push.services.mozilla.com"
               or host.endswith(".push.apple.com") or host.endswith(".notify.windows.com"))
    if (not allowed or parsed.scheme != "https" or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment or not parsed.path.startswith("/")):
        raise ValueError("This browser’s push notification service is not supported.")
    public, auth = decode(keys.get("p256dh")), decode(keys.get("auth"))
    if len(public) != 65 or len(auth) != 16:
        raise ValueError("Invalid notification subscription keys.")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    return {"endpoint": endpoint, "keys": {"p256dh": b64(public), "auth": b64(auth)}}


def keypair(db, subject):
    row = db.execute("SELECT * FROM phone_push_keys WHERE id=1").fetchone()
    if row is None:
        key = ec.generate_private_key(ec.SECP256R1())
        private = b64(key.private_numbers().private_value.to_bytes(32, "big"))
        public = b64(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
        db.execute("INSERT INTO phone_push_keys VALUES(1,?,?,?)", (private, public, subject))
        row = db.execute("SELECT * FROM phone_push_keys WHERE id=1").fetchone()
    return row


def eligible(db, digest, location=None):
    user = staff.session_from_digest(db, digest)
    return bool(user and not user.must_change_password and user.allows("sell")
                and (location is None or user.location in (None, location) and user.allows("sell", location)))


def enqueue(db, event_key, *, kind, payload, location=None, environment=None, order_id=None, revision=None,
            entity_id=None, endpoint=None):
    now = int(time.time())
    rows = db.execute("""SELECT p.endpoint,p.session_digest FROM phone_push_subscriptions p
        JOIN staff_sessions s ON s.digest=p.session_digest WHERE s.expires>? AND (? IS NULL OR p.endpoint=?)""",
                      (now, endpoint, endpoint)).fetchall()
    for row in rows:
        if eligible(db, row["session_digest"], location):
            db.execute("""INSERT OR IGNORE INTO phone_push_outbox
                (event_key,endpoint,kind,environment,order_id,revision,entity_id,location_id,payload,created)
                VALUES (?,?,?,?,?,?,?,?,?,?)""", (event_key, row["endpoint"], kind, environment, order_id,
                    revision, entity_id, location, json.dumps(payload), now))


def new_fsn(db, environment, order_id):
    row = db.execute("SELECT revision FROM fsn_orders WHERE environment=? AND order_id=?", (environment, order_id)).fetchone()
    enqueue(db, f"fsn:{environment}:{order_id}:{row[0]}", kind="fsn", environment=environment, order_id=order_id,
            revision=row[0], payload={"title": "Test FSN order" if environment == "development" else "New FSN order",
                "body": "An order is waiting for approval. Open the POS to review.", "url": "/pos?notification=fsn",
                "tag": f"fsn:{environment}:{order_id}"})


def new_order(db, entity_id, location):
    enqueue(db, f"order:{entity_id}", kind="order", entity_id=entity_id, location=location,
            payload={"title": "New shop order", "body": "A new order has been saved. Open the POS to review.",
                     "url": f"/pos?notification=order&order_id={entity_id}", "tag": f"order:{entity_id}"})


def still_needed(pos, db, row):
    subscription = db.execute("SELECT * FROM phone_push_subscriptions WHERE endpoint=?", (row["endpoint"],)).fetchone()
    if not subscription or not eligible(db, subscription["session_digest"], row["location_id"]):
        return None
    if row["kind"] == "fsn":
        if not fsn.enabled(pos.get_db) or fsn.active_environment(pos.get_db) != row["environment"]:
            return None
        if not db.execute("""SELECT 1 FROM fsn_orders WHERE environment=? AND order_id=? AND revision=?
            AND state='pending' AND acknowledged_at IS NULL AND in_inbox=1""",
                          (row["environment"], row["order_id"], row["revision"])).fetchone():
            return None
    if row["kind"] == "wire-delivered":
        if not fsn.enabled(pos.get_db) or fsn.active_environment(pos.get_db) != row["environment"]:
            return None
        if not db.execute("SELECT 1 FROM wire_out_orders WHERE entity_id=? AND environment=? AND remote_status='Complete'", (row["entity_id"], row["environment"])).fetchone():
            return None
    if row["kind"] in ("order", "wire-delivered") and not db.execute("""SELECT 1 FROM orders WHERE entity_id=?
        AND NOT EXISTS (SELECT 1 FROM refunded_order_removals WHERE entity_id=orders.entity_id)""",
                                                                (row["entity_id"],)).fetchone():
        return None
    return subscription


class PushSession(requests.Session):
    def post(self, url, **kwargs):
        # Subscription endpoints are bearer secrets. Never follow redirects or log them.
        return super().post(url, allow_redirects=False, **kwargs)


def tick(pos):
    if pos.DEMO_MODE:
        return
    now = int(time.time())
    with closing(pos.get_rw()) as db, db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='phone_push_outbox'").fetchone():
            return
        db.execute("""DELETE FROM phone_push_subscriptions WHERE NOT EXISTS
            (SELECT 1 FROM staff_sessions WHERE digest=session_digest AND expires>?)""", (now,))
        db.execute("DELETE FROM phone_push_outbox WHERE created<? OR attempts>=4", (now - 3600,))
        rows = db.execute("SELECT * FROM phone_push_outbox WHERE retry_at<=? AND lease_until<=? LIMIT 5", (now, now)).fetchall()
    for row in rows:
        lease = secrets.token_hex(16)
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            claimed = db.execute("""UPDATE phone_push_outbox SET lease=?,lease_until=? WHERE event_key=? AND endpoint=?
                AND lease_until<=? RETURNING *""", (lease, now + 60, row["event_key"], row["endpoint"], now)).fetchone()
            if not claimed:
                continue
            subscription = still_needed(pos, db, claimed)
            key = db.execute("SELECT * FROM phone_push_keys WHERE id=1").fetchone()
            if not subscription or not key:
                db.execute("DELETE FROM phone_push_outbox WHERE event_key=? AND endpoint=?", (row["event_key"], row["endpoint"]))
                continue
        status = 0
        try:
            with PushSession() as session:
                response = webpush(json.loads(subscription["subscription"]), data=claimed["payload"],
                    vapid_private_key=key["private_key"], vapid_claims={"sub": key["subject"]},
                    ttl=300, timeout=5, requests_session=session)
                status = response.status_code
        except WebPushException as exc:
            status = exc.response.status_code if exc.response is not None else 0
        except (requests.RequestException, ValueError, OSError):
            pass
        with closing(pos.get_rw()) as db, db:
            if status in (404, 410):
                db.execute("DELETE FROM phone_push_subscriptions WHERE endpoint=? AND session_digest=?",
                           (row["endpoint"], subscription["session_digest"]))
            if 200 <= status < 300 or status in (400, 401, 403, 404, 410):
                db.execute("DELETE FROM phone_push_outbox WHERE event_key=? AND endpoint=? AND lease=?",
                           (row["event_key"], row["endpoint"], lease))
            else:
                db.execute("""UPDATE phone_push_outbox SET attempts=attempts+1,retry_at=?,lease=NULL,lease_until=0
                    WHERE event_key=? AND endpoint=? AND lease=?""",
                           (int(time.time()) + 30 * 2 ** claimed["attempts"], row["event_key"], row["endpoint"], lease))


async def run(pos):
    while True:
        try:
            await run_in_threadpool(tick, pos)
        except (sqlite3.Error, ValueError, OSError):
            pos.LOGGER.warning("The phone notification check could not finish.")
        await asyncio.sleep(5)


def install(pos):
    @pos.app.get("/pos-sw.js")
    async def phone_push_worker():
        return FileResponse(pos.APP / "static" / "pos-sw.js", media_type="application/javascript",
                            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})

    @pos.app.get("/api/phone-notifications")
    async def phone_push_status(request: Request):
        if denied := await pos.guard(request):
            return denied
        digest = staff.digest(request.cookies[pos.COOKIE])
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            key = keypair(db, str(request.base_url).rstrip("/"))
            return {"public_key": key["public_key"], "subscribed": bool(db.execute(
                "SELECT 1 FROM phone_push_subscriptions WHERE session_digest=?", (digest,)).fetchone())}

    @pos.app.post("/api/phone-notifications")
    async def phone_push_subscribe(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request)
        try:
            subscription = valid_subscription(body)
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": str(exc)}, 400)
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            keypair(db, str(request.base_url).rstrip("/"))
            digest = staff.digest(request.cookies[pos.COOKIE])
            count = db.execute("SELECT count(*) FROM phone_push_subscriptions WHERE session_digest=?", (digest,)).fetchone()[0]
            if count >= 5 and not db.execute("SELECT 1 FROM phone_push_subscriptions WHERE endpoint=? AND session_digest=?",
                                            (subscription["endpoint"], digest)).fetchone():
                return JSONResponse({"error": "This session already has five notification subscriptions."}, 409)
            db.execute("""DELETE FROM phone_push_outbox WHERE endpoint=? AND EXISTS
                (SELECT 1 FROM phone_push_subscriptions WHERE endpoint=? AND session_digest<>?)""",
                       (subscription["endpoint"], subscription["endpoint"], digest))
            db.execute("""INSERT INTO phone_push_subscriptions(endpoint,subscription,session_digest,created) VALUES (?,?,?,?) ON CONFLICT(endpoint) DO UPDATE
                SET subscription=excluded.subscription,created=excluded.created,
                tested_at=CASE WHEN session_digest=excluded.session_digest THEN tested_at ELSE 0 END,
                session_digest=excluded.session_digest""",
                       (subscription["endpoint"], json.dumps(subscription), digest, int(time.time())))
        return {"ok": True}

    @pos.app.delete("/api/phone-notifications")
    async def phone_push_unsubscribe(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_rw()) as db, db:
            db.execute("DELETE FROM phone_push_subscriptions WHERE session_digest=?", (staff.digest(request.cookies[pos.COOKIE]),))
        return {"ok": True}

    @pos.app.post("/api/phone-notifications/test")
    async def phone_push_test(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT endpoint,tested_at FROM phone_push_subscriptions WHERE session_digest=?",
                              (staff.digest(request.cookies[pos.COOKIE]),)).fetchall()
            if not rows:
                return JSONResponse({"error": "Enable notifications on this device first."}, 409)
            if any(row["tested_at"] > int(time.time()) - 30 for row in rows):
                return JSONResponse({"error": "Wait 30 seconds before sending another test."}, 429)
            db.execute("UPDATE phone_push_subscriptions SET tested_at=? WHERE session_digest=?",
                       (int(time.time()), staff.digest(request.cookies[pos.COOKIE])))
            for row in rows:
                enqueue(db, "test:" + secrets.token_hex(16), kind="test", endpoint=row[0],
                        payload={"title": "Flower Shop POS", "body": "Phone notifications are working.",
                                 "url": "/pos", "tag": "pos-notification-test"})
        return {"ok": True}
