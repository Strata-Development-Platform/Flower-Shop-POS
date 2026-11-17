"""Code-only driver sessions, delivery proof, and the latest shared location."""

import base64
import binascii
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import hmac
from io import BytesIO
import math
import re
import secrets
import time
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import delivery_routing, financials, local_time, order_refunds, print_contacts, staff
    from .request_payloads import json_object
else:
    import delivery_routing, financials, local_time, order_refunds, print_contacts, staff
    from request_payloads import json_object


ROOT = "/delivery-log"
COOKIE = "pos_delivery_log"
SESSION_TTL = 12 * 60 * 60
LOCATION_FRESHNESS = 90
CODE_PATTERN = re.compile(r"[A-Za-z0-9]{8,32}")
MAX_BODY = 7 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS delivery_log_codes (
        driver_id INTEGER PRIMARY KEY REFERENCES staff_accounts(id), code_digest TEXT NOT NULL UNIQUE)""",
    """CREATE TABLE IF NOT EXISTS delivery_log_sessions (
        digest TEXT PRIMARY KEY, driver_id INTEGER NOT NULL REFERENCES delivery_log_codes(driver_id) ON DELETE CASCADE,
        expires INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS delivery_log_attempts (
        client TEXT PRIMARY KEY, attempts INTEGER NOT NULL, expires INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS delivery_log_locations (
        driver_id INTEGER PRIMARY KEY REFERENCES staff_accounts(id), session_digest TEXT,
        share_key TEXT, latitude REAL, longitude REAL, accuracy REAL, recorded_at TEXT, started_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS delivery_log_proof (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), driver_id INTEGER NOT NULL REFERENCES staff_accounts(id),
        delivered_at TEXT NOT NULL, recipient TEXT, note TEXT, photo BLOB, signature BLOB)""",
)

ACTIVE_DRIVER = """a.active = 1 AND EXISTS (
    SELECT 1 FROM staff_locations g JOIN locations l ON l.id=g.location_id
    WHERE g.staff_id=a.id AND g.grant_name='driver' AND l.active=1)"""

COMPLETED = """(p.entity_id IS NOT NULL OR d.outcome='delivered'
    OR lower(trim({status})) IN ('taken/delivered','delivered','completed'))"""
SCHEDULE_DAY = "coalesce(delivery_local_day(o.delivery_date,l.id),delivery_local_day(o.delivery_date_disp,l.id))"


def migrate(con):
    for statement in SCHEMA:
        con.execute(statement)


def error(message, status=400):
    return JSONResponse({"error": message}, status)


def session_digest(request):
    token = request.cookies.get(COOKIE, "")
    return staff.digest(token) if len(token) == 43 else ""


def driver_session(con, digest):
    return con.execute(f"""SELECT a.id,a.name,s.expires FROM delivery_log_sessions s
        JOIN staff_accounts a ON a.id=s.driver_id
        WHERE s.digest=? AND s.expires>? AND {ACTIVE_DRIVER}""", (digest, int(time.time()))).fetchone()


def code_digest(secret, code):
    return hmac.digest(secret, ("delivery-log:" + code.casefold()).encode(), "sha256").hex()


def proof_image(value, *, signature=False):
    if value in (None, ""):
        return None
    label = "signature" if signature else "photo"
    if not isinstance(value, str) or len(value) > (MAX_IMAGE * 4 // 3 + 8):
        raise ValueError(f"The {label} is too large.")
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > MAX_IMAGE:
            raise ValueError
        with Image.open(BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError
            clean = ImageOps.exif_transpose(image).convert("RGB")
            clean.thumbnail((1000, 450) if signature else (1800, 1800))
            output = BytesIO()
            clean.save(output, "PNG" if signature else "JPEG", quality=85, optimize=True)
            return output.getvalue()
    except (ValueError, binascii.Error, OSError, Image.DecompressionBombError):
        raise ValueError(f"Upload a valid {label} image.") from None


def scheduled_delivery(raw, zone):
    value = str(raw or "").strip()
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        for pattern in ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %I:%M %p"):
            try:
                stamp = datetime.strptime(value, pattern)
                break
            except ValueError:
                continue
        else:
            return financials.date_text(value), None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(ZoneInfo(zone))
    clock = stamp.strftime("%H:%M")
    return stamp.date().isoformat(), clock if clock != "00:00" or stamp.tzinfo is not None else None


def parse_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Choose a valid delivery date.")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError("Choose a valid delivery date.") from None


def driver_stops(con, pos, driver_id, *, day=None, eid=None):
    zones = {row[0]: staff.location_time_zone(con, row[0]) for row in con.execute("""
        SELECT l.id FROM locations l JOIN staff_locations g ON g.location_id=l.id
        WHERE l.active=1 AND g.staff_id=? AND g.grant_name='driver'""", (driver_id,))}
    con.create_function("delivery_local_day", 2,
                        lambda raw, location: scheduled_delivery(raw, zones.get(location, local_time.DEFAULT_ZONE))[0],
                        deterministic=True)
    completed = COMPLETED.format(status=pos.DELIVERY_STATUS_SQL)
    condition = "o.entity_id=?" if eid is not None else f"{SCHEDULE_DAY}=?"
    rows = con.execute(f"""SELECT o.entity_id,o.increment_id,{SCHEDULE_DAY} AS delivery_date,
        o.delivery_date AS schedule,o.delivery_date_disp AS schedule_display,
        o.shipping_name,o.shipping_addr_raw,o.recipient_text,o.recipient_lines,o.recipient_email,
        o.delivery_instructions,l.id AS location_id,l.name AS location_name,
        CASE WHEN {completed} THEN 'delivered' ELSE coalesce(d.outcome,'pending') END AS outcome,
        CASE WHEN {completed} THEN coalesce(p.note,CASE WHEN d.outcome='delivered' THEN d.note END) END AS note,
        CASE WHEN d.outcome='delivered' THEN d.actual_miles END AS actual_miles,
        CASE WHEN {completed} THEN coalesce(p.delivered_at,CASE WHEN d.outcome='delivered' THEN d.updated_at END) END AS delivered_at,
        CASE WHEN {completed} THEN a.name END AS delivered_by,
        d.outcome AS assignment_outcome
        FROM orders o
        JOIN locations l ON l.id=coalesce(o.fulfillment_location_id,1) AND l.active=1
        JOIN staff_locations g ON g.staff_id=? AND g.location_id=l.id AND g.grant_name='driver'
        LEFT JOIN delivery_assignments d ON d.entity_id=o.entity_id
        LEFT JOIN delivery_log_proof p ON p.entity_id=o.entity_id
        LEFT JOIN staff_accounts a ON a.id=coalesce(p.driver_id,CASE WHEN d.outcome='delivered' THEN d.driver_id END)
        WHERE {condition} AND {pos.DELIVERY_TYPES_SQL} AND NOT o.is_draft
        AND lower(trim({pos.DELIVERY_STATUS_SQL})) NOT IN ('cancelled','canceled','void','voided')
        AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=o.entity_id)""",
        (driver_id, eid if eid is not None else day)).fetchall()
    return rows, zones


def stop_view(row, zone):
    row = dict(row)
    row["recipient"] = "\n".join(print_contacts.identity_lines(row, "recipient")) or None
    row["address"] = "\n".join(print_contacts.postal_lines(row.pop("shipping_addr_raw"))) or None
    _, clock = scheduled_delivery(row.pop("schedule"), zone)
    display_day, display_clock = scheduled_delivery(row.pop("schedule_display"), zone)
    row["scheduled_time"] = clock or (display_clock if display_day == row["delivery_date"] else None)
    row["delivered_local"] = local_time.timestamp_label(row["delivered_at"], zone)
    for key in ("shipping_name", "recipient_text", "recipient_lines", "recipient_email", "assignment_outcome"):
        row.pop(key, None)
    return row


def sign_in(pos, code, client):
    now = int(time.time())
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM delivery_log_attempts WHERE expires<=?", (now,))
        attempts = dict(con.execute("SELECT client,attempts FROM delivery_log_attempts WHERE client IN (?, '*')", (client,)))
        if attempts.get(client, 0) >= 8 or attempts.get("*", 0) >= 120:
            return error("Too many attempts. Wait a few minutes and try again.", 429)
        driver = None
        if isinstance(code, str) and CODE_PATTERN.fullmatch(code):
            driver = con.execute(f"""SELECT a.id,a.name FROM delivery_log_codes c
                JOIN staff_accounts a ON a.id=c.driver_id WHERE c.code_digest=? AND {ACTIVE_DRIVER}""",
                (code_digest(pos.SECRET, code),)).fetchone()
        if not driver:
            con.executemany("""INSERT INTO delivery_log_attempts VALUES (?,1,?)
                ON CONFLICT(client) DO UPDATE SET attempts=attempts+1""", ((client, now + 300), ("*", now + 300)))
            return error("That delivery code did not work.", 401)
        con.execute("DELETE FROM delivery_log_attempts WHERE client=?", (client,))
        con.execute("DELETE FROM delivery_log_sessions WHERE expires<=?", (now,))
        token = secrets.token_urlsafe(32)
        con.execute("INSERT INTO delivery_log_sessions VALUES (?,?,?)", (staff.digest(token), driver["id"], now + SESSION_TTL))
    response = JSONResponse({"name": driver["name"]})
    response.set_cookie(COOKIE, token, max_age=SESSION_TTL, httponly=True, secure=True, samesite="strict", path=ROOT)
    return response


def completion_stop(con, pos, digest, eid, expected_day):
    driver = driver_session(con, digest)
    if not driver:
        return error("Enter your delivery code again.", 401)
    stops, _ = driver_stops(con, pos, driver["id"], eid=eid)
    if not stops or not stops[0]["delivery_date"]:
        return error("This delivery is unavailable.", 404)
    stop = stops[0]
    if stop["outcome"] == "delivered":
        return {"ok": True, "already_delivered": True}
    if expected_day and stop["delivery_date"] != expected_day:
        return error("This delivery date changed. Close the form and refresh the list.", 409)
    return stop, driver["id"]


def save_delivery(pos, digest, eid, data):
    try:
        day = parse_day(data["date"]) if "date" in data else None
    except ValueError as exc:
        return error(str(exc))
    # Decode outside the write transaction, then recheck access and outcome inside it.
    with closing(pos.get_db()) as con:
        check = completion_stop(con, pos, digest, eid, day)
        if not isinstance(check, tuple):
            return check
    name, note = data.get("recipient", ""), data.get("note", "")
    if not isinstance(name, str) or len(name) > 120 or not isinstance(note, str) or len(note) > 500:
        return error("Use up to 120 characters for the recipient name and 500 for the note.")
    try:
        actual_miles = delivery_routing.reported_miles(data.get("actual_miles"))
        photo = proof_image(data.get("photo"))
        signature = proof_image(data.get("signature"), signature=True)
    except ValueError as exc:
        return error(str(exc))
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        check = completion_stop(con, pos, digest, eid, day)
        if not isinstance(check, tuple):
            return check
        stop, driver_id = check
        stamp = pos.now_iso()
        note = note.strip() or None
        con.execute("INSERT INTO delivery_log_proof VALUES (?,?,?,?,?,?,?)",
                    (eid, driver_id, stamp, name.strip() or None, note, photo, signature))
        con.execute("""INSERT INTO delivery_assignments(entity_id,driver_id,outcome,note,updated_at,actual_miles)
            VALUES (?,?,'delivered',?,?,?) ON CONFLICT(entity_id) DO UPDATE SET
            driver_id=excluded.driver_id,outcome='delivered',note=excluded.note,
            updated_at=excluded.updated_at,actual_miles=excluded.actual_miles""",
                    (eid, driver_id, note, stamp, actual_miles))
        con.execute("UPDATE orders SET detail_status='Taken/Delivered',updated_at=? WHERE entity_id=?", (stamp, eid))
        actor = f"staff:{driver_id}:delivery-log"
        pos.audit(con, "delivery_assignments", eid, "outcome", stop["assignment_outcome"], "delivered", actor=actor)
        if actual_miles is not None:
            pos.audit(con, "delivery_assignments", eid, "actual_miles", None, actual_miles, actor=actor)
        pos.save_version(con, eid, actor, "delivery")
    return {"ok": True}


def delivery_record(con, eid):
    record = con.execute("""SELECT coalesce(p.delivered_at,d.updated_at) AS delivered_at,
        p.recipient,coalesce(p.note,d.note) AS note,a.name AS driver,
        p.photo IS NOT NULL AS has_photo,p.signature IS NOT NULL AS has_signature,
        CASE WHEN d.outcome='delivered' THEN d.actual_miles END AS actual_miles,
        coalesce(o.fulfillment_location_id,1) AS location_id
        FROM orders o LEFT JOIN delivery_log_proof p USING(entity_id)
        LEFT JOIN delivery_assignments d ON d.entity_id=o.entity_id AND d.outcome='delivered'
        JOIN staff_accounts a ON a.id=coalesce(p.driver_id,d.driver_id)
        WHERE o.entity_id=?""", (eid,)).fetchone()
    if record is None:
        return None
    result = dict(record)
    zone = staff.location_time_zone(con, record["location_id"])
    result["delivered_local"] = local_time.timestamp_label(record["delivered_at"], zone)
    return result


def proof_file(pos, eid, kind, *, include_removed=True):
    if kind not in ("photo", "signature"):
        return error("Delivery proof was not found.", 404)
    with closing(pos.get_db()) as con:
        if not include_removed and order_refunds.removed(con, eid):
            return error("Delivery proof was not found.", 404)
        row = con.execute(f"SELECT {kind} FROM delivery_log_proof WHERE entity_id=?", (eid,)).fetchone()
    if not row or row[0] is None:
        return error("Delivery proof was not found.", 404)
    return Response(row[0], media_type="image/jpeg" if kind == "photo" else "image/png",
                    headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})


def location_update(pos, digest, data):
    action = data.get("action")
    share = data.get("share_key")
    if action not in ("start", "update", "stop") or (action != "start" and (not isinstance(share, str) or len(share) != 24)):
        return error("Choose a location sharing action.")
    if action == "update":
        coords = (data.get("latitude"), data.get("longitude"), data.get("accuracy"))
        if any(type(value) not in (int, float) or not lower <= value <= upper
               or not math.isfinite(value) for value, (lower, upper) in zip(coords, ((-90, 90), (-180, 180), (0, 100000)))):
            return error("The phone did not provide a valid location.")
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        driver = driver_session(con, digest)
        if not driver:
            return error("Enter your delivery code again.", 401)
        driver_id = driver["id"]
        if action == "start":
            share = secrets.token_urlsafe(18)
            con.execute("""INSERT INTO delivery_log_locations(driver_id,session_digest,share_key,started_at) VALUES (?,?,?,?)
                ON CONFLICT(driver_id) DO UPDATE SET session_digest=excluded.session_digest,share_key=excluded.share_key,
                started_at=excluded.started_at""", (driver_id, digest, share, datetime.now(timezone.utc).isoformat()))
            return {"share_key": share}
        if action == "stop":
            con.execute("""UPDATE delivery_log_locations SET session_digest=NULL,share_key=NULL
                WHERE driver_id=? AND session_digest=? AND share_key=?""", (driver_id, digest, share))
            return {"ok": True}
        saved = con.execute("""UPDATE delivery_log_locations SET latitude=?,longitude=?,accuracy=?,recorded_at=?
            WHERE driver_id=? AND session_digest=? AND share_key=?""",
            (*coords, datetime.now(timezone.utc).isoformat(), driver_id, digest, share))
        if not saved.rowcount:
            return error("Location sharing stopped. Start sharing again to continue.", 409)
    return {"ok": True}


def admin_summary(pos):
    with closing(pos.get_db()) as con:
        drivers = [dict(row) for row in con.execute(f"""SELECT a.id,a.name,c.driver_id IS NOT NULL AS has_code,
            p.latitude,p.longitude,p.accuracy,p.recorded_at,p.started_at,s.expires
            FROM staff_accounts a LEFT JOIN delivery_log_codes c ON c.driver_id=a.id
            LEFT JOIN delivery_log_locations p ON p.driver_id=a.id
            LEFT JOIN delivery_log_sessions s ON s.digest=p.session_digest
            WHERE {ACTIVE_DRIVER} ORDER BY a.name COLLATE NOCASE,a.id""")]
        deliveries = [dict(row) for row in con.execute("""SELECT p.entity_id,p.delivered_at,p.recipient,
            p.photo IS NOT NULL AS has_photo,p.signature IS NOT NULL AS has_signature,a.name AS driver,
            o.increment_id,p.note,coalesce(o.fulfillment_location_id,1) AS location_id
            FROM delivery_log_proof p JOIN orders o USING(entity_id) JOIN staff_accounts a ON a.id=p.driver_id
            ORDER BY p.delivered_at DESC,p.entity_id DESC LIMIT 50""")]
    now = datetime.now(timezone.utc)
    for row in drivers:
        active = (row.pop("expires") or 0) > now.timestamp()
        started_at = row.pop("started_at")
        fresh = row["recorded_at"] and datetime.fromisoformat(row["recorded_at"]) >= now - timedelta(seconds=LOCATION_FRESHNESS)
        row["sharing"] = bool(active and fresh and started_at and row["recorded_at"] >= started_at)
    return {"drivers": drivers, "deliveries": deliveries}


def set_code(pos, driver_id, code):
    if code is not None and (not isinstance(code, str) or not CODE_PATTERN.fullmatch(code)):
        return error("Use 8 to 32 letters or numbers for the delivery code.")
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if not con.execute(f"SELECT 1 FROM staff_accounts a WHERE a.id=? AND {ACTIVE_DRIVER}", (driver_id,)).fetchone():
            return error("Choose an active driver.", 404)
        if code is not None:
            digest = code_digest(pos.SECRET, code)
            if con.execute("SELECT 1 FROM delivery_log_codes WHERE code_digest=? AND driver_id<>?", (digest, driver_id)).fetchone():
                return error("That code is already assigned to a different driver.", 409)
        con.execute("DELETE FROM delivery_log_codes WHERE driver_id=?", (driver_id,))
        con.execute("DELETE FROM delivery_log_locations WHERE driver_id=?", (driver_id,))
        if code is not None:
            con.execute("INSERT INTO delivery_log_codes VALUES (?,?)", (driver_id, digest))
        pos.audit(con, "delivery_log_codes", driver_id, "code", None, "configured" if code is not None else "revoked")
    return {"ok": True}


def install(pos):
    app = pos.app
    assets = pos.APP / "static" / "delivery-log"

    @app.get(ROOT, include_in_schema=False)
    async def delivery_log_page():
        return HTMLResponse(pos.with_credits((assets / "index.html").read_text(encoding="utf-8")), headers={
            "Permissions-Policy": "geolocation=(self), camera=(self)",
            "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer",
        })

    @app.get(ROOT + "/manifest.webmanifest", include_in_schema=False)
    async def delivery_log_manifest():
        return FileResponse(assets / "manifest.webmanifest", media_type="application/manifest+json")

    @app.post(ROOT + "/api/session")
    async def delivery_log_sign_in(request: Request):
        if request.url.scheme != "https":
            return error("Open the Delivery Log using its HTTPS address.", 403)
        data = await json_object(request)
        client = request.client.host if request.client else "unknown"
        return await run_in_threadpool(sign_in, pos, data.get("code"), client)

    @app.get(ROOT + "/api/stops")
    def delivery_log_stops(request: Request, date: str | None = None):
        with closing(pos.get_db()) as con:
            driver = driver_session(con, session_digest(request))
            if not driver:
                return error("Enter your delivery code to view deliveries.", 401)
            today = datetime.now(ZoneInfo(staff.location_time_zone(con, 1))).date().isoformat()
            try:
                day = today if date is None else parse_day(date)
            except ValueError as exc:
                return error(str(exc))
            stops, zones = driver_stops(con, pos, driver["id"], day=day)
            rows = [stop_view(row, zones[row["location_id"]]) for row in stops]
        rows.sort(key=lambda row: (row["outcome"] == "delivered", row["scheduled_time"] or "24:00", row["entity_id"]))
        return {"name": driver["name"], "date": day, "today": today, "rows": rows}

    @app.post(ROOT + "/api/stops/{eid}/delivered")
    async def delivery_log_delivered(eid: int, request: Request):
        digest = session_digest(request)
        if not digest:
            return error("Enter your delivery code again.", 401)
        return await run_in_threadpool(save_delivery, pos, digest, eid, await json_object(request, MAX_BODY))

    @app.post(ROOT + "/api/location")
    async def delivery_log_location(request: Request):
        return await run_in_threadpool(location_update, pos, session_digest(request), await json_object(request))

    @app.post(ROOT + "/api/logout")
    def delivery_log_sign_out(request: Request):
        digest = session_digest(request)
        if digest:
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                con.execute("UPDATE delivery_log_locations SET session_digest=NULL,share_key=NULL WHERE session_digest=?", (digest,))
                con.execute("DELETE FROM delivery_log_sessions WHERE digest=?", (digest,))
        response = JSONResponse({"ok": True})
        response.delete_cookie(COOKIE, path=ROOT, secure=True, httponly=True, samesite="strict")
        return response

    @app.get("/api/admin/delivery-log")
    async def delivery_log_admin(request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(admin_summary, pos)

    @app.put("/api/admin/delivery-log/codes/{driver_id}")
    async def delivery_log_admin_code(driver_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        data = await json_object(request)
        if "code" not in data:
            return error("Enter a new code or explicitly revoke it.")
        return await run_in_threadpool(set_code, pos, driver_id, data["code"])

    @app.get("/api/admin/delivery-log/proof/{order_id}/{kind}")
    async def delivery_log_admin_proof(order_id: int, kind: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(proof_file, pos, order_id, kind)

    @app.get("/api/order/{eid}/delivery-proof/{kind}")
    async def order_delivery_proof(eid: int, kind: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(proof_file, pos, eid, kind, include_removed=staff.CURRENT.get().admin)
