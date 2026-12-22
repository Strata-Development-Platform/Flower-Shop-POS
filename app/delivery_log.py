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
    from . import demo_customers, demo_proof, dispatch, delivery_routing, financials, fsn_orders, local_time, order_refunds, print_contacts, staff
    from .request_payloads import json_object
else:
    import demo_customers, demo_proof, dispatch, delivery_routing, financials, fsn_orders, local_time, order_refunds, print_contacts, staff
    from request_payloads import json_object


# A blank key keeps legacy formats and offset timestamps in the candidate set.
# The screen's existing parser still decides the actual day and time zone.
DAY_KEY_SQL = """CASE
    WHEN delivery_date GLOB '????-??-??' OR delivery_date GLOB '????-??-?? 00:00:00'
    THEN CASE WHEN date(delivery_date)=substr(delivery_date,1,10) THEN substr(delivery_date,1,10) ELSE '' END
    WHEN delivery_date IS NOT NULL OR delivery_date_disp IS NOT NULL THEN '' END"""
STATUS_SQL = """CASE WHEN lower(trim(status)) IN ('canceled','cancelled','void','voided') THEN status
    ELSE coalesce(nullif(detail_status, ''), status, '') END"""

ROOT = "/delivery-log"
COOKIE = "pos_delivery_log"
SESSION_TTL = 12 * 60 * 60
LOCATION_FRESHNESS = 90
CODE_PATTERN = re.compile(r"[A-Za-z0-9]{4,32}")
MAX_BODY = 7 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024

# Pending stops have no delivery outcome or proof. Only completed tickets enter
# delivery_log_paper, which is also used by reports, linking and notifications.
PAPER_STOP_SCHEMA = """CREATE TABLE IF NOT EXISTS delivery_log_paper_stops (
    request_key TEXT PRIMARY KEY NOT NULL,
    location_id INTEGER NOT NULL REFERENCES locations(id),
    created_by INTEGER NOT NULL REFERENCES staff_accounts(id),
    delivery_day TEXT NOT NULL, scheduled_time TEXT, ticket_reference TEXT,
    destination TEXT NOT NULL, address TEXT)"""
PAPER_SCHEMA = """CREATE TABLE IF NOT EXISTS delivery_log_paper (
    id INTEGER PRIMARY KEY AUTOINCREMENT, entity_id INTEGER UNIQUE REFERENCES orders(entity_id) ON DELETE SET NULL,
    location_id INTEGER NOT NULL REFERENCES locations(id), driver_id INTEGER NOT NULL REFERENCES staff_accounts(id),
    created_by INTEGER NOT NULL REFERENCES staff_accounts(id), request_key TEXT NOT NULL UNIQUE,
    delivery_day TEXT NOT NULL, delivery_time TEXT, recorded_at TEXT NOT NULL,
    ticket_reference TEXT, destination TEXT NOT NULL, address TEXT, recipient TEXT, note TEXT,
    actual_miles REAL CHECK(actual_miles>=0), photo BLOB, signature BLOB)"""
PAPER_LINK = "EXISTS (SELECT 1 FROM delivery_log_paper paper WHERE paper.entity_id=orders.entity_id)"
POSITION_SCHEMA = """CREATE TABLE IF NOT EXISTS delivery_log_delivery_locations (
    id INTEGER PRIMARY KEY, entity_id INTEGER UNIQUE REFERENCES delivery_log_proof(entity_id) ON DELETE CASCADE,
    paper_id INTEGER UNIQUE REFERENCES delivery_log_paper(id) ON DELETE CASCADE,
    driver_id INTEGER NOT NULL REFERENCES staff_accounts(id), latitude REAL NOT NULL, longitude REAL NOT NULL,
    accuracy REAL, recorded_at TEXT NOT NULL, captured_at TEXT NOT NULL,
    CHECK ((entity_id IS NULL) != (paper_id IS NULL)))"""
REPORT_REMOVAL_SCHEMA = """CREATE TABLE IF NOT EXISTS delivery_log_report_removals (
    source TEXT NOT NULL CHECK(source IN ('paper','order')), record_id INTEGER NOT NULL,
    removed_by INTEGER NOT NULL REFERENCES staff_accounts(id), removed_at TEXT NOT NULL,
    PRIMARY KEY(source,record_id))"""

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
    PAPER_STOP_SCHEMA,
    "CREATE INDEX IF NOT EXISTS idx_paper_stops_day ON delivery_log_paper_stops(delivery_day,location_id)",
    PAPER_SCHEMA,
    POSITION_SCHEMA,
    REPORT_REMOVAL_SCHEMA,
    "CREATE INDEX IF NOT EXISTS idx_delivery_log_paper_day ON delivery_log_paper(delivery_day,location_id)",
)

ACTIVE_DRIVER = """a.active = 1 AND EXISTS (
    SELECT 1 FROM staff_locations g JOIN locations l ON l.id=g.location_id
    WHERE g.staff_id=a.id AND g.grant_name='driver' AND l.active=1)"""

COMPLETED = """(p.entity_id IS NOT NULL OR paper.entity_id IS NOT NULL OR d.outcome='delivered'
    OR lower(trim({status})) IN ('taken/delivered','delivered','completed'))"""
SCHEDULE_DAY = "coalesce(delivery_local_day(o.delivery_date,l.id),delivery_local_day(o.delivery_date_disp,l.id))"


def migrate(con):
    for statement in (*SCHEMA, *dispatch.SCHEMA.values()):
        con.execute(statement)
    con.execute("CREATE INDEX IF NOT EXISTS dispatch_by_route ON dispatch_items(route,done,position)")
    con.execute("CREATE INDEX IF NOT EXISTS dispatch_by_day ON dispatch_routes(location,day,state)")


def error(message, status=400):
    return JSONResponse({"error": message}, status)


def report_removed(con, source, record_id):
    if source == 'order':
        paper = con.execute('SELECT id FROM delivery_log_paper WHERE entity_id=?', (record_id,)).fetchone()
        if paper:
            source, record_id = 'paper', paper[0]
    return con.execute('SELECT 1 FROM delivery_log_report_removals WHERE source=? AND record_id=?',
                       (source, record_id)).fetchone() is not None


def capture_delivery_location(con, source, record_id, driver_id, stamp):
    """Freeze the validated phone position in the same transaction as completion.

    Later tracking updates, edits, proof uploads and logout never change this evidence.
    Legacy and office-entered records deliberately have no invented delivery position.
    """
    key = "entity_id" if source == "order" else "paper_id"
    con.execute(f"""INSERT INTO delivery_log_delivery_locations
        ({key},driver_id,latitude,longitude,accuracy,recorded_at,captured_at)
        SELECT ?,driver_id,latitude,longitude,accuracy,recorded_at,?
        FROM delivery_log_locations WHERE driver_id=?""", (record_id, stamp, driver_id))


def check_delivery_location(con, driver_id, digest, data):
    if data.get("without_location") is True:
        if "location_share_key" in data:
            return error("Choose one location option.")
        return None
    key = data.get("location_share_key")
    cutoff = datetime.fromtimestamp(time.time() - LOCATION_FRESHNESS, timezone.utc).isoformat()
    if isinstance(key, str) and con.execute("""SELECT 1 FROM delivery_log_locations
        WHERE driver_id=? AND session_digest=? AND share_key=? AND latitude IS NOT NULL
        AND longitude IS NOT NULL AND recorded_at>=? AND recorded_at>=started_at""",
        (driver_id, digest, key, cutoff)).fetchone():
        return None
    return JSONResponse({"error": "No current location is available. Retry location sharing or save without location.",
                         "location_required": True}, 409)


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
    if not value:
        return None, None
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


def paper_time_label(day, clock):
    stamp = datetime.fromisoformat(f"{day}T{clock}" if clock else day)
    return stamp.strftime("%b %d, %Y %I:%M %p" if clock else "%b %d, %Y")


def driver_locations(con, driver_id):
    return [dict(row) for row in con.execute("""
        SELECT l.id,l.name FROM locations l JOIN staff_locations g ON g.location_id=l.id
        WHERE l.active=1 AND g.staff_id=? AND g.grant_name='driver' ORDER BY l.name,l.id""", (driver_id,))]


def driver_stops(con, pos, driver_id, *, day=None, eid=None):
    zones = {row["id"]: staff.location_time_zone(con, row["id"]) for row in driver_locations(con, driver_id)}
    con.create_function("delivery_local_day", 2,
                        lambda raw, location: scheduled_delivery(raw, zones.get(location, local_time.DEFAULT_ZONE))[0],
                        deterministic=True)
    completed = COMPLETED.format(status=pos.DELIVERY_STATUS_SQL)
    condition = "o.entity_id=?" if eid is not None else f"{SCHEDULE_DAY}=?"
    rows = con.execute(f"""SELECT o.entity_id,o.increment_id,{SCHEDULE_DAY} AS delivery_date,
        o.delivery_date AS schedule,o.delivery_date_disp AS schedule_display,
        lower(trim({pos.DELIVERY_STATUS_SQL})) AS dispatch_status,
        o.shipping_name,o.shipping_addr_raw,o.recipient_text,o.recipient_lines,o.recipient_email,
        o.delivery_instructions,l.id AS location_id,l.name AS location_name,
        CASE WHEN {completed} THEN 'delivered' ELSE coalesce(d.outcome,'pending') END AS outcome,
        CASE WHEN paper.id IS NOT NULL THEN paper.note
             WHEN {completed} THEN coalesce(p.note,CASE WHEN d.outcome='delivered' THEN d.note END) END AS note,
        CASE WHEN paper.id IS NOT NULL THEN paper.actual_miles WHEN d.outcome='delivered' THEN d.actual_miles END AS actual_miles,
        CASE WHEN {completed} THEN coalesce(p.delivered_at,CASE WHEN d.outcome='delivered' THEN d.updated_at END) END AS delivered_at,
        paper.delivery_day AS paper_day,paper.delivery_time AS paper_time,
        coalesce(paper.driver_id,p.driver_id,CASE WHEN d.outcome='delivered' THEN d.driver_id END) AS proof_driver,
        paper.id AS paper_id,paper.ticket_reference,
        CASE WHEN paper.id IS NOT NULL THEN paper.photo ELSE p.photo END IS NOT NULL AS has_photo,
        CASE WHEN paper.id IS NOT NULL THEN paper.signature ELSE p.signature END IS NOT NULL AS has_signature,
        EXISTS (SELECT 1 FROM delivery_log_report_removals x
            WHERE x.source=CASE WHEN paper.id IS NULL THEN 'order' ELSE 'paper' END
            AND x.record_id=coalesce(paper.id,o.entity_id)) AS report_deleted,
        CASE WHEN {completed} THEN a.name END AS delivered_by,
        d.outcome AS assignment_outcome
        FROM orders o
        JOIN locations l ON l.id=coalesce(o.fulfillment_location_id,o.selling_location_id,1) AND l.active=1
        JOIN staff_locations g ON g.staff_id=? AND g.location_id=l.id AND g.grant_name='driver'
        LEFT JOIN delivery_assignments d ON d.entity_id=o.entity_id
        LEFT JOIN delivery_log_proof p ON p.entity_id=o.entity_id
        LEFT JOIN delivery_log_paper paper ON paper.entity_id=o.entity_id
        LEFT JOIN staff_accounts a ON a.id=coalesce(paper.driver_id,p.driver_id,CASE WHEN d.outcome='delivered' THEN d.driver_id END)
        WHERE {condition} AND {pos.DELIVERY_TYPES_SQL} AND NOT o.is_draft
        AND NOT {pos.fsn_orders.rejected_order('o')}
        AND lower(trim({pos.DELIVERY_STATUS_SQL})) NOT IN ('cancelled','canceled','void','voided')
        AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=o.entity_id)""",
        (driver_id, eid if eid is not None else day)).fetchall()
    return rows, zones


RECIPIENT_PHONE = re.compile(
    r"(?:(?:phone|tel|telephone|mobile|home|cell)\s*:\s*)?(" + print_contacts.PHONE_NUMBER +
    r")(?:\s*[-–]\s*[^\d]+)?", re.IGNORECASE | re.ASCII)


def stop_view(row, zone, driver_id):
    row = dict(row)
    status = row.pop("dispatch_status", "")
    row["ready"] = status in dispatch.READY
    row["out_for_delivery"] = status == dispatch.OUT
    row["recipient"] = "\n".join(print_contacts.identity_lines(row, "recipient")) or None
    channels = print_contacts.order_contact(row, "recipient").channels
    row["recipient_phone"] = next((match[1] for line in channels if (match := RECIPIENT_PHONE.fullmatch(line))), None)
    row["address"] = "\n".join(print_contacts.postal_lines(row.pop("shipping_addr_raw"))) or None
    _, clock = scheduled_delivery(row.pop("schedule"), zone)
    display_day, display_clock = scheduled_delivery(row.pop("schedule_display"), zone)
    row["scheduled_time"] = clock or (display_clock if display_day == row["delivery_date"] else None)
    paper_day, paper_time = row.pop("paper_day"), row.pop("paper_time")
    row["delivered_local"] = (paper_time_label(paper_day, paper_time) if paper_day else
                              local_time.timestamp_label(row["delivered_at"], zone))
    row["can_add_proof"] = row.pop("proof_driver") == driver_id and not (row["has_photo"] and row["has_signature"])
    if row['report_deleted']:
        row.update(has_photo=False, has_signature=False, can_add_proof=False)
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
    if not dispatch.can_complete(con, pos, eid, driver["id"]):
        return error("This stop is reserved or has changed. Refresh your route.", 409)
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
    practice = getattr(pos, "LIVE_DEMO", False)
    if practice:
        data = {**data, "without_location": True, "photo": None, "signature": None}
    name, note = data.get("recipient", ""), data.get("note", "")
    if not isinstance(name, str) or len(name) > 120 or not isinstance(note, str) or len(note) > 500:
        return error("Use up to 120 characters for the recipient name and 500 for the note.")
    try:
        actual_miles = delivery_routing.reported_miles(data.get("actual_miles"))
        photo = demo_proof.doorstep() if practice else proof_image(data.get("photo"))
        signature = demo_proof.signature(eid % 16) if practice else proof_image(data.get("signature"), signature=True)
    except ValueError as exc:
        return error(str(exc))
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        check = completion_stop(con, pos, digest, eid, day)
        if not isinstance(check, tuple):
            return check
        stop, driver_id = check
        route = dispatch.membership(con, eid)
        if data.get("route") != (route["id"] if route else None):
            return error("The route changed. Refresh your stops.", 409)
        if required := check_delivery_location(con, driver_id, digest, data):
            return required
        stamp = pos.now_iso()
        note = note.strip() or None
        con.execute("INSERT INTO delivery_log_proof VALUES (?,?,?,?,?,?,?)",
                    (eid, driver_id, stamp, name.strip() or None, note, photo, signature))
        if practice:
            place = demo_customers.destinations().get(stop["shipping_addr_raw"])
            if place:
                demo_proof.location(con, eid, driver_id, stamp, place)
                if actual_miles is None:
                    actual_miles = place.outbound
        elif data.get("without_location") is not True:
            capture_delivery_location(con, "order", eid, driver_id, stamp)
        con.execute("""INSERT INTO delivery_assignments(entity_id,driver_id,outcome,note,updated_at,actual_miles)
            VALUES (?,?,'delivered',?,?,?) ON CONFLICT(entity_id) DO UPDATE SET
            driver_id=excluded.driver_id,outcome='delivered',note=excluded.note,
            updated_at=excluded.updated_at,actual_miles=excluded.actual_miles""",
                    (eid, driver_id, note, stamp, actual_miles))
        con.execute("UPDATE orders SET detail_status='Taken/Delivered',updated_at=? WHERE entity_id=?", (stamp, eid))
        if not practice:
            fsn_orders.queue_delivery(con, eid, stamp)
        actor = f"staff:{driver_id}:delivery-log"
        pos.audit(con, "delivery_assignments", eid, "outcome", stop["assignment_outcome"], "delivered", actor=actor)
        if actual_miles is not None:
            pos.audit(con, "delivery_assignments", eid, "actual_miles", None, actual_miles, actor=actor)
        dispatch.completed(con, pos, eid, actor)
        pos.save_version(con, eid, actor, "delivery")
    return {"ok": True}


def delivery_record(con, eid):
    if report_removed(con, 'order', eid):
        return None
    paper = con.execute("""SELECT p.delivery_day,p.delivery_time,p.recipient,p.note,a.name AS driver,
        p.photo IS NOT NULL AS has_photo,p.signature IS NOT NULL AS has_signature,p.actual_miles,p.location_id,
        p.ticket_reference FROM delivery_log_paper p JOIN staff_accounts a ON a.id=p.driver_id
        WHERE p.entity_id=?""", (eid,)).fetchone()
    if paper is not None:
        result = dict(paper)
        result["delivered_local"] = paper_time_label(paper["delivery_day"], paper["delivery_time"])
        return result
    record = con.execute("""SELECT coalesce(p.delivered_at,d.updated_at) AS delivered_at,
        p.recipient,coalesce(p.note,d.note) AS note,a.name AS driver,
        p.photo IS NOT NULL AS has_photo,p.signature IS NOT NULL AS has_signature,
        CASE WHEN d.outcome='delivered' THEN d.actual_miles END AS actual_miles,
        coalesce(o.fulfillment_location_id,o.selling_location_id,1) AS location_id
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
        if report_removed(con, 'order', eid):
            return error("Delivery proof was not found.", 404)
        if not include_removed and order_refunds.removed(con, eid):
            return error("Delivery proof was not found.", 404)
        row = con.execute(f"""SELECT {kind} FROM delivery_log_paper WHERE entity_id=?
            UNION ALL SELECT {kind} FROM delivery_log_proof WHERE entity_id=?""", (eid, eid)).fetchone()
    return proof_response(row, kind)


def proof_response(row, kind):
    if not row or row[0] is None:
        return error("Delivery proof was not found.", 404)
    return Response(row[0], media_type="image/jpeg" if kind == "photo" else "image/png",
                    headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'"})


def delivery_text(data, key, label, limit):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"Use up to {limit} characters for {label}.")
    return value.strip() or None


def completion_fields(data):
    return {
        "recipient": delivery_text(data, "recipient", "the name of the person who received it", 120),
        "note": delivery_text(data, "note", "the delivery note", 500),
        "actual_miles": delivery_routing.reported_miles(data.get("actual_miles")),
    }


def paper_destination(data):
    day = parse_day(data.get("date"))
    clock = data.get("time") or None
    if clock is not None and (not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)):
        raise ValueError("Enter a valid delivery time.")
    destination = delivery_text(data, "destination", "the recipient or destination", 120)
    if not destination:
        raise ValueError("Enter the recipient or destination on the paper ticket.")
    return {"delivery_day": day, "delivery_time": clock, "destination": destination,
            "address": delivery_text(data, "address", "the delivery address", 400),
            "ticket_reference": delivery_text(data, "ticket_reference", "the paper ticket reference", 80)}


def paper_fields(data):
    return paper_destination(data) | completion_fields(data)


def proof_changes(data):
    return {kind: proof_image(data[kind], signature=(kind == "signature"))
            for kind in ("photo", "signature") if kind in data}


def create_paper(pos, data, *, digest=None):
    if digest is not None and not authenticated_driver(pos, digest):
        return error("Enter your delivery code again.", 401)
    try:
        location = data.get("location_id")
        if type(location) is not int:
            raise ValueError("Choose the location that handled the delivery.")
        key = data.get("request_key")
        if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key):
            raise ValueError("Reopen the delivery form and try again.")
        fields = paper_fields(data) | proof_changes(data)
    except ValueError as exc:
        return error(str(exc))
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if digest is not None:
            driver = driver_session(con, digest)
            if not driver:
                return error("Enter your delivery code again.", 401)
            creator = driver_id = driver["id"]
            if location not in {row["id"] for row in driver_locations(con, driver_id)}:
                return error("Choose a location where you drive.", 403)
            actor = f"staff:{creator}:delivery-log"
        else:
            creator = staff.CURRENT.get().id
            driver_id = data.get("driver_id", creator)
            if not valid_driver(con, driver_id):
                return error("Choose the driver who delivered the order.")
            actor = staff.actor()
        existing = con.execute("SELECT id,created_by FROM delivery_log_paper WHERE request_key=?", (key,)).fetchone()
        if existing:
            if existing["created_by"] != creator:
                return error("Reopen the delivery form and try again.", 409)
            return {"ok": True, "id": existing["id"]}
        if digest is not None:
            if required := check_delivery_location(con, driver_id, digest, data):
                return required
        if not con.execute("SELECT 1 FROM locations WHERE id=? AND active=1", (location,)).fetchone():
            return error("Choose an active location.")
        today = datetime.now(ZoneInfo(staff.location_time_zone(con, location)))
        if fields["delivery_day"] > today.date().isoformat():
            return error("Choose today or an earlier delivery date.")
        if not fields["delivery_time"] and fields["delivery_day"] == today.date().isoformat():
            fields["delivery_time"] = today.strftime("%H:%M")
        fields.update(location_id=location, driver_id=driver_id, created_by=creator, request_key=key, recorded_at=pos.now_iso())
        return record_paper(pos, con, fields, actor, digest is not None and data.get("without_location") is not True)


def record_paper(pos, con, fields, actor, with_position):
    cursor = con.execute(f"INSERT INTO delivery_log_paper({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                         tuple(fields.values()))
    if with_position:
        capture_delivery_location(con, "paper", cursor.lastrowid, fields["driver_id"], fields["recorded_at"])
    pos.audit(con, "delivery_log_paper", cursor.lastrowid, "create", None, fields["delivery_day"], actor=actor)
    return {"ok": True, "id": cursor.lastrowid}


def schedule_paper(pos, digest, data):
    location, key = data.get("location_id"), data.get("request_key")
    if type(location) is not int or not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key):
        return error("Choose a location and reopen the form if needed.")
    try:
        fields = paper_destination(data)
    except ValueError as exc:
        return error(str(exc))
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        driver = driver_session(con, digest)
        if not driver:
            return error("Enter your delivery code again.", 401)
        if location not in {row["id"] for row in driver_locations(con, driver["id"])}:
            return error("Choose a location where you drive.", 403)
        # A lost response can be retried even after a second driver completed the stop.
        existing = con.execute("""SELECT created_by,location_id FROM delivery_log_paper_stops WHERE request_key=?
            UNION ALL SELECT created_by,location_id FROM delivery_log_paper WHERE request_key=?""",
            (key, "stop:" + key)).fetchone()
        if existing:
            if existing["created_by"] != driver["id"] or existing["location_id"] != location:
                return error("Reopen the delivery form and try again.", 409)
        else:
            con.execute("""INSERT INTO delivery_log_paper_stops
                (request_key,location_id,created_by,delivery_day,scheduled_time,destination,address,ticket_reference)
                VALUES (?,?,?,?,?,?,?,?)""", (key, location, driver["id"], fields["delivery_day"],
                fields["delivery_time"], fields["destination"], fields["address"], fields["ticket_reference"]))
            pos.audit(con, "delivery_log_paper_stops", key, "schedule", None, fields["delivery_day"],
                      actor=f"staff:{driver['id']}:delivery-log")
    return {"ok": True, "paper_stop_id": key}


def complete_paper(pos, digest, key, data):
    if not authenticated_driver(pos, digest):
        return error("Enter your delivery code again.", 401)
    if not re.fullmatch(r"[a-f0-9]{32}", key):
        return error("Paper ticket not found.", 404)
    try:
        expected = parse_day(data.get("date"))
        fields = completion_fields(data) | proof_changes(data)
    except ValueError as exc:
        return error(str(exc))
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        driver = driver_session(con, digest)
        if not driver:
            return error("Enter your delivery code again.", 401)
        locations = {row["id"] for row in driver_locations(con, driver["id"])}
        stop = con.execute("SELECT * FROM delivery_log_paper_stops WHERE request_key=?", (key,)).fetchone()
        if not stop:
            done = con.execute("SELECT location_id FROM delivery_log_paper WHERE request_key=?", ("stop:" + key,)).fetchone()
            if done and done["location_id"] in locations:
                return {"ok": True, "already_delivered": True}
        if not stop or stop["location_id"] not in locations:
            return error("Paper ticket not found.", 404)
        if expected != stop["delivery_day"]:
            return error("Refresh the list and check the delivery date.", 409)
        now = datetime.now(ZoneInfo(staff.location_time_zone(con, stop["location_id"])))
        if expected > now.date().isoformat():
            return error("This paper ticket is scheduled for a future date.", 409)
        if required := check_delivery_location(con, driver["id"], digest, data):
            return required
        fields.update({name: stop[name] for name in ("location_id", "created_by", "delivery_day",
                                                     "ticket_reference", "destination", "address")})
        fields.update(driver_id=driver["id"], request_key="stop:" + key, recorded_at=pos.now_iso(),
                      delivery_time=now.strftime("%H:%M") if expected == now.date().isoformat() else None)
        result = record_paper(pos, con, fields, f"staff:{driver['id']}:delivery-log", data.get("without_location") is not True)
        con.execute("DELETE FROM delivery_log_paper_stops WHERE request_key=?", (key,))
        return result


def pending_paper_stops(con, day, locations):
    if not locations:
        return []
    slots = ",".join("?" for _ in locations)
    return [dict(row) for row in con.execute(f"""SELECT p.request_key AS paper_stop_id, p.ticket_reference,
        p.destination AS recipient, p.address, p.scheduled_time, p.delivery_day AS delivery_date,
        p.location_id, l.name AS location_name, 'pending' AS outcome, NULL AS entity_id
        FROM delivery_log_paper_stops p JOIN locations l ON l.id=p.location_id
        WHERE p.delivery_day=? AND p.location_id IN ({slots}) ORDER BY p.scheduled_time IS NULL,p.scheduled_time,p.rowid""",
        (day, *locations))]


def valid_driver(con, driver_id):
    return type(driver_id) is int and con.execute("SELECT 1 FROM staff_accounts WHERE id=?", (driver_id,)).fetchone()


def authenticated_driver(pos, digest):
    with closing(pos.get_db()) as con:
        return driver_session(con, digest) is not None


def add_driver_proof(pos, digest, source, record_id, data):
    if source not in {"paper", "order"}:
        return error("Delivery record unavailable.", 404)
    if not authenticated_driver(pos, digest):
        return error("Enter your delivery code again.", 401)
    try:
        images = {kind: value for kind, value in proof_changes(data).items() if value is not None}
    except ValueError as exc:
        return error(str(exc))
    if not images:
        return error("Add a photo or signature to continue.")
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        driver = driver_session(con, digest)
        if not driver:
            return error("Enter your delivery code again.", 401)
        driver_id = driver["id"]
        if report_removed(con, source, record_id):
            return error("Delivery record unavailable.", 404)
        if source == "paper":
            row = con.execute("SELECT driver_id,location_id FROM delivery_log_paper WHERE id=?", (record_id,)).fetchone()
            if not row or row["driver_id"] != driver_id or row["location_id"] not in {
                location["id"] for location in driver_locations(con, driver_id)
            }:
                return error("Delivery record unavailable.", 404)
            table, key = "delivery_log_paper", "id"
        else:
            stops, _ = driver_stops(con, pos, driver_id, eid=record_id)
            if not stops or stops[0]["proof_driver"] != driver_id or stops[0]["paper_id"] is not None:
                return error("Delivery record unavailable.", 404)
            table, key = "delivery_log_proof", "entity_id"
        if required := check_delivery_location(con, driver_id, digest, data):
            return required
        if source == "order":
            con.execute("""INSERT OR IGNORE INTO delivery_log_proof(entity_id,driver_id,delivered_at,note)
                SELECT entity_id,driver_id,updated_at,note FROM delivery_assignments
                WHERE entity_id=? AND outcome='delivered'""", (record_id,))
        for kind, image in images.items():
            updated = con.execute(f"UPDATE {table} SET {kind}=? WHERE {key}=? AND {kind} IS NULL", (image, record_id))
            if updated.rowcount:
                pos.audit(con, table, record_id, kind, None, "added", actor=f"staff:{driver_id}:delivery-log")
    return {"ok": True}


def paper_driver_stops(con, driver_id, day, scheduled_ids, locations):
    if not locations:
        return []
    slots = ",".join("?" for _ in locations)
    rows = con.execute(f"""SELECT p.id AS paper_id,p.entity_id,p.ticket_reference,p.destination AS recipient,p.address,
        p.location_id,l.name AS location_name,a.name AS delivered_by,p.driver_id,p.delivery_day AS delivery_date,
        p.delivery_time,p.note,p.actual_miles,p.photo IS NOT NULL AS has_photo,p.signature IS NOT NULL AS has_signature,
        o.increment_id FROM delivery_log_paper p JOIN locations l ON l.id=p.location_id
        JOIN staff_accounts a ON a.id=p.driver_id LEFT JOIN orders o USING(entity_id)
        WHERE p.delivery_day=? AND p.location_id IN ({slots})
        AND NOT EXISTS (SELECT 1 FROM delivery_log_report_removals x WHERE x.source='paper' AND x.record_id=p.id)
        ORDER BY p.delivery_time,p.id""", (day, *locations))
    results = []
    for row in rows:
        if row["entity_id"] in scheduled_ids:
            continue
        item = dict(row)
        item["outcome"] = "delivered"
        item["delivered_local"] = paper_time_label(day, item.pop("delivery_time"))
        item["can_add_proof"] = item.pop("driver_id") == driver_id and not (item["has_photo"] and item["has_signature"])
        results.append(item)
    return results


HISTORY_SQL = """WITH raw_records AS (
    SELECT 'paper' AS source,p.id AS record_id,p.entity_id,p.location_id,p.driver_id,p.delivery_day,p.delivery_time,
        p.recorded_at,NULL AS delivered_at,p.ticket_reference,p.destination,p.address,p.recipient,p.note,p.actual_miles,
        p.photo IS NOT NULL AS has_photo,p.signature IS NOT NULL AS has_signature
    FROM delivery_log_paper p
    UNION ALL
    SELECT 'order',o.entity_id,o.entity_id,coalesce(o.fulfillment_location_id,o.selling_location_id,1),coalesce(p.driver_id,d.driver_id),
        NULL,NULL,coalesce(p.delivered_at,d.updated_at),coalesce(p.delivered_at,d.updated_at),NULL,
        o.shipping_name,o.shipping_addr_raw,p.recipient,coalesce(p.note,d.note),d.actual_miles,
        p.photo IS NOT NULL,p.signature IS NOT NULL
    FROM orders o LEFT JOIN delivery_log_proof p USING(entity_id)
    LEFT JOIN delivery_assignments d ON d.entity_id=o.entity_id AND d.outcome='delivered'
    WHERE (p.entity_id IS NOT NULL OR d.entity_id IS NOT NULL)
        AND NOT EXISTS (SELECT 1 FROM delivery_log_paper paper WHERE paper.entity_id=o.entity_id)
), records AS (SELECT * FROM raw_records r WHERE NOT EXISTS (
    SELECT 1 FROM delivery_log_report_removals x WHERE x.source=r.source AND x.record_id=r.record_id))
SELECT r.*,route.name AS route_name,a.name AS driver,l.name AS location_name,o.increment_id,coalesce(o.selling_location_id,1) AS selling_location_id,
    coalesce(r.delivery_day,log_local_day(r.delivered_at,r.location_id)) AS log_day,
    coalesce(r.delivery_time,log_local_clock(r.delivered_at,r.location_id)) AS log_clock
FROM records r JOIN locations l ON l.id=r.location_id JOIN staff_accounts a ON a.id=r.driver_id
LEFT JOIN orders o ON o.entity_id=r.entity_id
LEFT JOIN dispatch_items item ON item.entity_id=r.entity_id AND item.done
LEFT JOIN dispatch_routes route ON route.id=item.route"""


def delivery_history(pos, requested_day, unlinked, query, page, calendar=False):
    with closing(pos.get_db()) as con:
        con.execute("BEGIN")
        zones = {row[0]: staff.location_time_zone(con, row[0]) for row in con.execute("SELECT id FROM locations")}
        zone = zones.get(staff.CURRENT.get().location, zones[1])
        today = datetime.now(ZoneInfo(zone)).date().isoformat()
        try:
            day = today if requested_day is None else parse_day(requested_day)
        except ValueError as exc:
            return error(str(exc))
        con.create_function("log_local_day", 2, lambda value, location: scheduled_delivery(value, zones[location])[0],
                            deterministic=True)
        con.create_function("log_local_clock", 2, lambda value, location: scheduled_delivery(value, zones[location])[1],
                            deterministic=True)
        conditions = ["r.source='paper' AND r.entity_id IS NULL" if unlinked else
                      "coalesce(r.delivery_day,log_local_day(r.delivered_at,r.location_id))=?"]
        params = [] if unlinked else [day]
        if query:
            conditions.append("""instr(lower(coalesce(r.ticket_reference,'') || ' ' || coalesce(r.destination,'') || ' ' ||
                coalesce(r.address,'') || ' ' || coalesce(r.recipient,'') || ' ' ||
                coalesce(o.increment_id,'') || ' ' || a.name || ' ' || coalesce(route.name,'')),lower(?))>0""")
            params.append(query)
        days = {}
        if calendar and not unlinked:
            month_filter = ["substr(coalesce(r.delivery_day,log_local_day(r.delivered_at,r.location_id)),1,7)=?", *conditions[1:]]
            days = dict(con.execute("SELECT log_day,count(*) FROM (" + HISTORY_SQL + " WHERE "
                                    + " AND ".join(month_filter) + ") GROUP BY log_day", (day[:7], *params[1:])))
        rows = con.execute(HISTORY_SQL + " WHERE " + " AND ".join(conditions) + """
            ORDER BY log_day DESC, coalesce(r.delivery_time,log_local_clock(r.delivered_at,r.location_id),'') DESC,
            r.recorded_at DESC,r.record_id DESC,r.source DESC LIMIT 51 OFFSET ?""", (*params, (page - 1) * 50)).fetchall()
        result = []
        for row in rows[:50]:
            item = dict(row)
            item["delivered_local"] = (paper_time_label(row["delivery_day"], row["delivery_time"]) if row["source"] == "paper"
                                       else local_time.timestamp_label(row["delivered_at"], zones[row["location_id"]]))
            result.append(item)
    return {"rows": result, "date": day, "today": today, "has_more": len(rows) > 50, **({"days": days} if calendar else {})}


def history_proof(pos, source, record_id, kind):
    if kind not in {"photo", "signature"}:
        return error("Delivery proof was not found.", 404)
    if source == "order":
        return proof_file(pos, record_id, kind)
    if source != "paper":
        return error("Delivery proof was not found.", 404)
    with closing(pos.get_db()) as con:
        if report_removed(con, source, record_id):
            return error("Delivery proof was not found.", 404)
        row = con.execute(f"SELECT {kind} FROM delivery_log_paper WHERE id=?", (record_id,)).fetchone()
    return proof_response(row, kind)


def matching_orders(pos, record_id, query):
    with closing(pos.get_db()) as con:
        paper = con.execute("SELECT location_id,ticket_reference FROM delivery_log_paper WHERE id=?", (record_id,)).fetchone()
        if not paper:
            return error("Paper delivery was not found.", 404)
        term = (query if query is not None else paper["ticket_reference"] or "").strip()
        if not term:
            return {"rows": []}
        rows = con.execute(f"""SELECT entity_id,increment_id,shipping_name,shipping_addr_raw,delivery_date,
            EXISTS (SELECT 1 FROM delivery_log_proof p WHERE p.entity_id=orders.entity_id) AS has_recorded_proof
            FROM orders
            WHERE coalesce(fulfillment_location_id,selling_location_id,1)=? AND {pos.DELIVERY_TYPES_SQL} AND NOT is_draft
            AND lower(trim({pos.DELIVERY_STATUS_SQL})) NOT IN ('cancelled','canceled','void','voided')
            AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=orders.entity_id)
            AND (instr(lower(increment_id),lower(?))>0 OR instr(lower(shipping_name),lower(?))>0
                OR instr(lower(recipient_text),lower(?))>0)
            ORDER BY (increment_id=? COLLATE NOCASE) DESC,entity_id DESC LIMIT 20""",
            (paper["location_id"], term, term, term, term)).fetchall()
        return {"rows": [dict(row) for row in rows]}


def link_paper(pos, record_id, eid, *, use_paper_proof=False):
    if eid is not None and type(eid) is not int:
        return error("Choose an order to link.")
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        paper = con.execute("SELECT entity_id,location_id,delivery_day,delivery_time FROM delivery_log_paper WHERE id=?",
                            (record_id,)).fetchone()
        if not paper:
            return error("Paper delivery was not found.", 404)
        if eid == paper["entity_id"]:
            return {"ok": True}
        if eid is not None:
            order = con.execute(f"""SELECT 1 FROM orders WHERE entity_id=? AND coalesce(fulfillment_location_id,selling_location_id,1)=?
                AND {pos.DELIVERY_TYPES_SQL} AND NOT is_draft
                AND lower(trim({pos.DELIVERY_STATUS_SQL})) NOT IN ('cancelled','canceled','void','voided')""",
                (eid, paper["location_id"])).fetchone()
            if not order or order_refunds.removed(con, eid):
                return error("Choose a delivery order at this fulfillment location.", 409)
            if con.execute("SELECT 1 FROM delivery_log_paper WHERE entity_id=?", (eid,)).fetchone():
                return error("This order is already linked to a different paper delivery.", 409)
            if not use_paper_proof and con.execute("SELECT 1 FROM delivery_log_proof WHERE entity_id=?", (eid,)).fetchone():
                return error("This order already has a delivery record. Confirm which proof to show.", 409)
        con.execute("UPDATE delivery_log_paper SET entity_id=? WHERE id=?", (eid, record_id))
        if eid is not None:
            dispatch.completed(con, pos, eid, staff.actor())
            fsn_orders.queue_delivery(con, eid, delivery_day=paper["delivery_day"], delivery_time=paper["delivery_time"])
        pos.audit(con, "delivery_log_paper", record_id, "entity_id", paper["entity_id"], eid)
    return {"ok": True}


def edit_history(pos, source, record_id, data):
    if source not in {"paper", "order"}:
        return error("Delivery record unavailable.", 404)
    remove = data.get("remove") is True
    try:
        fields = {} if remove else (paper_fields(data) if source == "paper" else completion_fields(data)) | proof_changes(data)
        driver = data.get("driver_id")
    except ValueError as exc:
        return error(str(exc))
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if not remove and not valid_driver(con, driver):
            return error("Choose the driver who delivered the order.")
        if source == "paper":
            table, key = "delivery_log_paper", "id"
            row = con.execute("SELECT entity_id,location_id FROM delivery_log_paper WHERE id=?", (record_id,)).fetchone()
            if not row:
                return error("Paper delivery was not found.", 404)
            if remove:
                con.execute("DELETE FROM delivery_log_paper WHERE id=?", (record_id,))
                pos.audit(con, table, record_id, "remove", row["entity_id"], None)
                return {"ok": True}
            location = data.get("location_id")
            if type(location) is not int or not con.execute("SELECT 1 FROM locations WHERE id=?", (location,)).fetchone():
                return error("Choose a fulfillment location.")
            if row["entity_id"] is not None and location != row["location_id"]:
                return error("Unlink this delivery before changing its location.", 409)
            today = datetime.now(ZoneInfo(staff.location_time_zone(con, location))).date().isoformat()
            if fields["delivery_day"] > today:
                return error("Choose today or an earlier delivery date.")
            fields["location_id"] = location
        else:
            table, key = "delivery_log_proof", "entity_id"
            order = con.execute(f"""SELECT coalesce(fulfillment_location_id,selling_location_id,1) AS location_id FROM orders
                WHERE entity_id=? AND NOT ({PAPER_LINK})
                AND (EXISTS (SELECT 1 FROM delivery_log_proof WHERE entity_id=orders.entity_id)
                  OR EXISTS (SELECT 1 FROM delivery_assignments WHERE entity_id=orders.entity_id AND outcome='delivered'))""",
                (record_id,)).fetchone()
            if not order:
                return error("Order delivery was not found.", 404)
            if remove:
                con.execute("UPDATE delivery_log_proof SET photo=NULL,signature=NULL WHERE entity_id=?", (record_id,))
                pos.audit(con, table, record_id, "proof", "recorded", "removed")
                return {"ok": True}
            if "date" in data or "time" in data:
                try:
                    day = parse_day(data.get("date"))
                    clock = data.get("time")
                    if not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
                        raise ValueError("Enter a valid delivery time.")
                    zone = ZoneInfo(staff.location_time_zone(con, order["location_id"]))
                    stamp = datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=zone)
                    if stamp > datetime.now(zone):
                        raise ValueError("Choose a delivery time in the past.")
                    fields["delivered_at"] = stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
                except ValueError as exc:
                    return error(str(exc))
            con.execute("""INSERT OR IGNORE INTO delivery_log_proof(entity_id,driver_id,delivered_at,note)
                SELECT entity_id,driver_id,updated_at,note FROM delivery_assignments
                WHERE entity_id=? AND outcome='delivered'""", (record_id,))
            con.execute("""UPDATE delivery_assignments SET driver_id=?,note=?,actual_miles=?,updated_at=coalesce(?,updated_at)
                WHERE entity_id=? AND outcome='delivered'""",
                (driver, fields["note"], fields.pop("actual_miles"), fields.get("delivered_at"), record_id))
        fields["driver_id"] = driver
        con.execute(f"UPDATE {table} SET {','.join(f'{name}=?' for name in fields)} WHERE {key}=?",
                    (*fields.values(), record_id))
        pos.audit(con, table, record_id, "edit", None, ", ".join(fields))
    return {"ok": True}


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
            o.increment_id,p.note,coalesce(o.fulfillment_location_id,o.selling_location_id,1) AS location_id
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
    if getattr(pos, "LIVE_DEMO", False) and driver_id in pos.demo.DRIVER_CODES:
        return error("The public demo driver codes are reserved.", 403)
    if code is not None and (not isinstance(code, str) or not CODE_PATTERN.fullmatch(code)):
        return error("Use 4 to 32 letters or numbers for the delivery code.")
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
    dispatch.install(pos)
    app = pos.app
    assets = pos.APP / "static" / "delivery-log"

    @app.get(ROOT, include_in_schema=False)
    async def delivery_log_page(request: Request):
        page = (assets / "index.html").read_text(encoding="utf-8")
        practice = getattr(pos, "LIVE_DEMO", False)
        if practice:
            user = await run_in_threadpool(pos.current_staff, request.cookies.get(pos.COOKIE))
            page = pos.demo.driver_page(page, user.id if user else None)
        return HTMLResponse(pos.with_credits(page), headers={
            "Permissions-Policy": "geolocation=(), camera=()" if practice else "geolocation=(self), camera=(self)",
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
            con.execute("BEGIN")
            stops, zones = driver_stops(con, pos, driver["id"], day=day)
            rows = [stop_view(row, zones[row["location_id"]], driver["id"]) for row in stops]
            locations = driver_locations(con, driver["id"])
            paper = pending_paper_stops(con, day, zones)
            paper.extend(paper_driver_stops(con, driver["id"], day, {stop["entity_id"] for stop in rows}, zones))
            routes, rows, notices, other_day, lists = dispatch.driver_view(con, pos, driver["id"], day, rows, locations)
            origins = {loc: pos.directions_origin(con, loc) for loc in {row["location_id"] for row in rows}}
            for row in rows:
                row["directions_origin"] = origins[row["location_id"]]
        rows.sort(key=lambda row: (row["outcome"] == "delivered", row.get("position", 1000000), row["scheduled_time"] or "24:00", row["entity_id"]))
        rows.extend(paper)
        if getattr(pos, "LIVE_DEMO", False):
            # Demo delivery proof is generated on completion. The public app cannot upload proof.
            for row in rows:
                row["can_add_proof"] = False
        return {"name": driver["name"], "date": day, "today": today, "rows": rows, "locations": locations, "routes": routes,
                "lists": lists, "notices": notices, "other_route_day": other_day}

    @app.post(ROOT + "/api/stops/{eid}/delivered")
    async def delivery_log_delivered(eid: int, request: Request):
        digest = session_digest(request)
        if not digest:
            return error("Enter your delivery code again.", 401)
        return await run_in_threadpool(save_delivery, pos, digest, eid, await json_object(request, MAX_BODY))

    @app.post(ROOT + "/api/paper-stops")
    async def schedule_paper_stop(request: Request):
        digest = session_digest(request)
        if not digest:
            return error("Enter your delivery code again.", 401)
        return await run_in_threadpool(schedule_paper, pos, digest, await json_object(request))

    @app.post(ROOT + "/api/paper-stops/{key}/delivered")
    async def deliver_paper_stop(key: str, request: Request):
        digest = session_digest(request)
        if not digest:
            return error("Enter your delivery code again.", 401)
        return await run_in_threadpool(complete_paper, pos, digest, key, await json_object(request, MAX_BODY))

    @app.post(ROOT + "/api/paper")
    async def delivery_log_paper(request: Request):
        digest = session_digest(request)
        if not digest:
            return error("Enter your delivery code again.", 401)
        return await run_in_threadpool(create_paper, pos, await json_object(request, MAX_BODY), digest=digest)

    @app.post(ROOT + "/api/proof/{source}/{record_id}")
    async def delivery_log_add_proof(source: str, record_id: int, request: Request):
        digest = session_digest(request)
        if not digest:
            return error("Enter your delivery code again.", 401)
        return await run_in_threadpool(add_driver_proof, pos, digest, source, record_id, await json_object(request, MAX_BODY))

    @app.get(ROOT + "/api/proof/{source}/{record_id}/{kind}")
    def delivery_log_view_proof(source: str, record_id: int, kind: str, request: Request):
        if kind not in {"photo", "signature"}:
            return error("Delivery proof was not found.", 404)
        with closing(pos.get_db()) as con:
            con.execute("BEGIN")
            driver = driver_session(con, session_digest(request))
            if not driver:
                return error("Enter your delivery code again.", 401)
            if report_removed(con, source, record_id):
                return error("Delivery proof was not found.", 404)
            if source == "paper":
                row = con.execute(f"""SELECT p.{kind} FROM delivery_log_paper p
                    JOIN staff_locations g ON g.staff_id=? AND g.location_id=p.location_id AND g.grant_name='driver'
                    JOIN locations l ON l.id=p.location_id AND l.active=1 WHERE p.id=?""", (driver["id"], record_id)).fetchone()
            elif source == "order":
                stops, _ = driver_stops(con, pos, driver["id"], eid=record_id)
                row = con.execute(f"SELECT {kind} FROM delivery_log_proof WHERE entity_id=?", (record_id,)).fetchone() if (
                    stops and stops[0]["paper_id"] is None) else None
            else:
                row = None
            return proof_response(row, kind)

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

    @app.get("/api/delivery-history")
    async def delivery_history_list(request: Request, date: str | None = None, unlinked: bool = False,
                                    q: str = "", page: int = 1, calendar: bool = False):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(delivery_history, pos, date, unlinked, q.strip()[:120], min(max(page, 1), 100000), calendar)

    @app.get("/api/delivery-history/proof/{source}/{record_id}/{kind}")
    async def delivery_history_proof(source: str, record_id: int, kind: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(history_proof, pos, source, record_id, kind)

    @app.get("/api/delivery-history/report/{source}/{record_id}")
    async def delivery_history_report(source: str, record_id: int, request: Request, format: str = "html"):
        if denied := await pos.guard(request):
            return denied
        if __package__:
            from . import delivery_reports
        else:
            import delivery_reports
        return await run_in_threadpool(delivery_reports.report, pos, source, record_id, format == "pdf")

    @app.get("/api/delivery-history/ticket/{source}/{record_id}")
    async def delivery_history_ticket(source: str, record_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        if __package__:
            from . import delivery_reports
        else:
            import delivery_reports
        return await run_in_threadpool(delivery_reports.ticket, pos, source, record_id)

    @app.get("/api/admin/delivery-history/options")
    async def delivery_history_options(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            return {"locations": [dict(row) for row in con.execute("SELECT id,name,active FROM locations ORDER BY name,id")],
                    "staff": [dict(row) for row in con.execute("SELECT id,name,active FROM staff_accounts ORDER BY name,id")]}

    @app.post("/api/admin/delivery-history/paper")
    async def delivery_history_create(request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(create_paper, pos, await json_object(request, MAX_BODY))

    @app.get("/api/admin/delivery-history/paper/{record_id}/orders")
    async def delivery_history_matches(record_id: int, request: Request, q: str | None = None):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(matching_orders, pos, record_id, q[:120] if q is not None else None)

    @app.put("/api/admin/delivery-history/paper/{record_id}/order")
    async def delivery_history_link(record_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        data = await json_object(request)
        if "entity_id" not in data:
            return error("Choose an order to link or unlink this delivery.")
        return await run_in_threadpool(link_paper, pos, record_id, data["entity_id"],
                                       use_paper_proof=data.get("use_paper_proof") is True)

    @app.put("/api/admin/delivery-history/{source}/{record_id}")
    async def delivery_history_edit(source: str, record_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(edit_history, pos, source, record_id, await json_object(request, MAX_BODY))

    @app.delete("/api/admin/delivery-history/{source}/{record_id}")
    async def delivery_history_delete(source: str, record_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        data = await json_object(request)
        if data.get('confirmed') is not True:
            return error('Confirm deletion of this delivery report.', 409)
        if __package__:
            from . import delivery_reports
        else:
            import delivery_reports
        return await run_in_threadpool(delivery_reports.delete_report, pos, source, record_id)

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
