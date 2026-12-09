"""Public inquiries and opt-in, read-only order history. No POS sessions are issued."""
from contextlib import closing
from datetime import date
import hashlib
import hmac
import json
import re
import secrets
import smtplib
import sqlite3
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import customer_email, smtp_relay, staff, statement_email, storefront_payments
    from .request_payloads import json_object
else:
    import customer_email, smtp_relay, staff, statement_email, storefront_payments
    from request_payloads import json_object

INQUIRIES = """CREATE TABLE IF NOT EXISTS storefront_inquiries (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, kind TEXT NOT NULL, details TEXT NOT NULL,
    closed INTEGER NOT NULL DEFAULT 0, notice TEXT NOT NULL DEFAULT 'pending')"""
HISTORY = """CREATE TABLE IF NOT EXISTS storefront_history (
    reference TEXT PRIMARY KEY, email TEXT NOT NULL, ordered TEXT NOT NULL, summary TEXT NOT NULL)"""
FLAGS = ("contact_form", "consultations", "order_history", "inquiry_notices")


def migrate(db):
    db.execute(INQUIRIES)
    db.execute(HISTORY)
    db.execute("CREATE INDEX IF NOT EXISTS storefront_history_email ON storefront_history(email,ordered)")
    # Ephemeral challenges and throttles are deliberately excluded from backups.
    db.execute("""CREATE TABLE IF NOT EXISTS storefront_codes (
        mailbox TEXT PRIMARY KEY, digest TEXT NOT NULL, expires INTEGER NOT NULL, attempts INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS storefront_limits (
        stamp INTEGER NOT NULL, kind TEXT NOT NULL, client TEXT NOT NULL, mailbox TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS storefront_limits_time ON storefront_limits(stamp)")


def response(data, status=200, background=None):
    return JSONResponse(data, status, background=background, headers={
        "Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow",
        "X-Content-Type-Options": "nosniff"})


def field(body, key, limit, required=True):
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\0" in value or (required and not value.strip()):
        raise ValueError(f"Check {key.replace('_', ' ')}. Use up to {limit} characters.")
    return value.strip()


def email_of(body):
    email = field(body, "email", 254)
    if (not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", email)
            or customer_email.is_placeholder(email)):
        raise ValueError("Enter a working email address.")
    smtp_relay.validate_address(email, "email address")
    return email.lower()


def digest(pos, purpose, value):
    return hmac.new(pos.SECRET, (purpose + "\0" + value).encode(), hashlib.sha256).hexdigest()


def reserve(db, pos, kind, client, email, now):
    db.execute("DELETE FROM storefront_limits WHERE stamp<=?", (now - 900,))
    db.execute("DELETE FROM storefront_codes WHERE expires<=?", (now,))
    ip = digest(pos, "client", client)
    mailbox = digest(pos, "email", email)
    total, local, address = db.execute(
        "SELECT count(*),coalesce(sum(client=?),0),coalesce(sum(mailbox=?),0) FROM storefront_limits WHERE kind=?",
        (ip, mailbox, kind)).fetchone()
    if total >= 200 or local >= 15 or address >= (10 if kind == "verify" else 4):
        return False
    db.execute("INSERT INTO storefront_limits VALUES (?,?,?,?)", (now, kind, ip, mailbox))
    return True


def send(pos, email, subject, text):
    with closing(pos.get_db()) as db:
        settings = pos.read_settings(db)
    relay, password = statement_email.configuration(pos, settings)
    message, _ = statement_email.customer_message(settings, relay, {"email": email}, subject)
    message.set_content(text)
    slots, _ = statement_email.budget(pos, relay, statement_email.relay_key(relay), reserve=True)
    if not slots:
        raise ValueError("Mailbox limit reached.")
    with smtp_relay.connected(relay, password) as connection:
        connection.send_message(message)


def notify(pos, key, email):
    try:
        send(pos, email, "website inquiry", "A new inquiry is waiting in Settings > Website > Inquiries.")
        state = "sent"
    except (ValueError, OSError, smtplib.SMTPException, smtp_relay.RelayError, sqlite3.Error):
        state = "failed"
    with closing(pos.get_rw()) as db, db:
        db.execute("UPDATE storefront_inquiries SET notice=? WHERE id=?", (state, key))


def mail_code(pos, email, code):
    try:
        # Return the same public response for every address, but avoid using
        # the shared POS relay to send unsolicited mail to unknown addresses.
        with closing(pos.get_db()) as db:
            if not history(db, email):
                return
        send(pos, email, "order history code",
             f"Your one-time order history code is {code}. It expires in 10 minutes. "
             "If you did not request this, ignore this email. Do not share the code.")
    except (ValueError, OSError, smtplib.SMTPException, smtp_relay.RelayError, sqlite3.Error):
        pos.LOGGER.warning("Website order history email could not be delivered.")


def history(db, email):
    # Only customer-facing summaries. Never return the checkout payload or arbitrary POS tickets.
    rows = [dict(r) for r in db.execute(
        "SELECT reference,ordered,summary FROM storefront_history WHERE email=? ORDER BY ordered DESC LIMIT 100",
        (email,))]
    for r in db.execute("""SELECT s.request_key,s.created_at,s.status,d.status AS decision FROM storefront_requests s
            LEFT JOIN web_order_decisions d ON d.source='request' AND d.request_key=s.request_key
            WHERE lower(trim(json_extract(details,'$.email')))=? ORDER BY created_at DESC LIMIT 100""", (email,)):
        status = (r["decision"] or "").capitalize() or {"new":"Received", "draft":"Under review", "closed":"Closed"}[r["status"]]
        rows.append(dict(reference=r["request_key"][:12].upper(), ordered=r["created_at"][:10],
                         summary="Website request · " + status))
    for r in db.execute("""SELECT s.*,g.id AS attempt_id,g.status,g.ledger_key,date(s.created,'unixepoch') AS ordered
            FROM storefront_payment_sessions s JOIN gateway_payment_attempts g ON g.checkout_key=s.request_key
            WHERE g.status IN ('approved','posted') AND g.environment='production'
            AND lower(trim(json_extract(s.checkout,'$.customer_email')))=?
            ORDER BY s.created DESC LIMIT 100""", (email,)):
        if r["status"]=="approved":
            state=storefront_payments.web_orders.public_state(db,{"checkout_key":r["request_key"],"id":r["attempt_id"]})
            summary={"awaiting_acceptance":"Payment received, awaiting shop acceptance",
                     "refund_review":"Payment return under review","rejected":"Declined by shop, payment reversed"}[state]
            rows.append(dict(reference=r["request_key"][:12].upper(),ordered=r["ordered"],summary=summary))
            continue
        try:
            confirmation = storefront_payments.posted_confirmation(db, r, dict(r))
        except ValueError:
            continue
        rows.append(dict(reference=confirmation["order_number"], ordered=r["ordered"], summary="Website checkout"))
    return sorted(rows, key=lambda row: row["ordered"], reverse=True)[:100]


def inquiry(body, kind):
    result = dict(name=field(body, "name", 120), email=email_of(body),
                  phone=field(body, "phone", 40, False), message=field(body, "message", 4000))
    if kind == "consultation":
        when = field(body, "date", 10, False)
        if when:
            try:
                when = date.fromisoformat(when).isoformat()
            except ValueError:
                raise ValueError("Check the event date.") from None
        guests = field(body, "guests", 6, False)
        if guests and not re.fullmatch("[0-9]{1,6}", guests):
            raise ValueError("Enter the estimated guest count.")
        result.update(date=when, guests=guests, location=field(body, "location", 240, False))
    return result


def submit(pos, site, action, body, client):
    flags = {"contact":"contact_form", "consultation":"consultations", "code":"order_history", "verify":"order_history"}
    now = int(time.time())
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
        shop = json.loads(saved[0])["shop"] if saved and saved[0] and site.live_enabled(db) else {}
        if action == "newsletter":
            enabled = (shop.get("heritage_layout") == "bloom" and shop.get("newsletter_mode") != "off"
                       and site.design_key(db) == "virginia-heritage")
        else:
            enabled = action in flags and shop.get(flags[action])
        if not enabled:
            return response({"error":"This service is unavailable."}, 404)
        if body.get("website"):
            return response({"error":"Please leave the website field empty."}, 400)
        email = email_of(body)
        if not reserve(db, pos, action, client, email, now):
            return response({"error":"Please wait 15 minutes before trying again."}, 429)
        if action in ("contact", "consultation", "newsletter"):
            if action == "newsletter":
                if body.get("consent") != "subscribe":
                    raise ValueError("Please request a newsletter subscription.")
                details = dict(name=email, email=email, phone="",
                               message="Requested email updates and offers through the website footer. Confirm the address before adding it to the mailing list.")
            else:
                details = inquiry(body, action)
            key = secrets.token_hex(16)
            notice = bool(shop.get("inquiry_notices") and shop.get("email"))
            db.execute("INSERT INTO storefront_inquiries(id,created,kind,details,notice) VALUES (?,?,?,?,?)",
                       (key, pos.now_iso(), action, json.dumps(details), "pending" if notice else "off"))
            return response({"message":("Thank you. The shop received your newsletter request." if action == "newsletter"
                                        else "Thank you. The shop received your inquiry."),
                             "reference":key[:12].upper()},
                            background=BackgroundTask(notify, pos, key, shop["email"]) if notice else None)
        mailbox = digest(pos, "email", email)
        if action == "code":
            code = f"{secrets.randbelow(100000000):08d}"
            db.execute("INSERT OR REPLACE INTO storefront_codes VALUES (?,?,?,0)",
                       (mailbox, digest(pos, mailbox, code), now + 600))
            return response({"message":"If we have orders for this address, check your email for an eight-digit code. Use the latest code within 10 minutes. If it does not arrive, contact the shop."},
                            background=BackgroundTask(mail_code, pos, email, code))
        code = field(body, "code", 8)
        challenge = db.execute("SELECT * FROM storefront_codes WHERE mailbox=?", (mailbox,)).fetchone()
        if not challenge or challenge["attempts"] >= 5 or not hmac.compare_digest(
                challenge["digest"], digest(pos, mailbox, code)):
            db.execute("UPDATE storefront_codes SET attempts=attempts+1 WHERE mailbox=?", (mailbox,))
            return response({"error":"Invalid or expired code. Check the latest email or request another code."}, 400)
        db.execute("DELETE FROM storefront_codes WHERE mailbox=?", (mailbox,))
        return response({"rows":history(db, email)})


def import_history(pos, body):
    rows = body.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 5000 or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Choose 1 to 5,000 reviewed order summaries.")
    added = 0
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for row in rows:
            ref = field(row, "reference", 100)
            try:
                day = date.fromisoformat(field(row, "ordered", 10)).isoformat()
            except ValueError:
                raise ValueError("Use YYYY-MM-DD for order dates.") from None
            values = (email_of(row), day, field(row, "summary", 300))
            old = db.execute("SELECT email,ordered,summary FROM storefront_history WHERE reference=?", (ref,)).fetchone()
            if old:
                if tuple(old) != values:
                    raise ValueError(f"Conflicting order reference {ref}. Nothing was imported.")
                continue
            db.execute("INSERT INTO storefront_history VALUES (?,?,?,?)", (ref, *values))
            added += 1
        pos.audit(db, "storefront_history", "import", "rows", None, added)
    return {"added":added}


def inbox(pos, closed, offset):
    with closing(pos.get_db()) as db:
        rows = db.execute("SELECT * FROM storefront_inquiries WHERE closed=? ORDER BY created DESC,id LIMIT 51 OFFSET ?",
                          (int(closed), offset)).fetchall()
        return {"more":len(rows)>50, "rows":[{**dict(r), "details":json.loads(r["details"])} for r in rows[:50]]}


def review(pos, key, closed):
    if type(closed) is not bool:
        raise ValueError("Choose open or closed.")
    with closing(pos.get_rw()) as db, db:
        if not db.execute("UPDATE storefront_inquiries SET closed=? WHERE id=?", (int(closed), key)).rowcount:
            raise ValueError("Inquiry not found.")
        pos.audit(db, "storefront_inquiries", key, "closed", None, int(closed))
    return {"ok":True}


def install(pos, site):
    def denied():
        actor = staff.CURRENT.get()
        return pos.DEMO_MODE or not actor or not actor.admin or actor.must_change_password

    async def run(function, *args):
        try:
            return response(await run_in_threadpool(function, pos, *args))
        except ValueError as exc:
            return response({"error":str(exc)}, 400)

    @pos.app.post("/website-visitor/{action}", include_in_schema=False)
    async def visitor(action: str, request: Request):
        if not site.public_request(request) or pos.DEMO_MODE:
            return response({"error":"Unavailable."}, 404)
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return response({"error":"Submit from the shop website."}, 403)
        try:
            body = await json_object(request, 32768)
            return await run_in_threadpool(submit, pos, site, action, body,
                                           request.client.host if request.client else "unknown")
        except ValueError as exc:
            return response({"error":str(exc)}, 400)
        except sqlite3.Error:
            return response({"error":"The shop could not process your request. Try again later."}, 503)

    @pos.app.get("/api/admin/storefront/inquiries")
    async def inquiries(closed: bool=False, offset: int=0):
        if denied():
            return response({"error":"Access denied."}, 403)
        return await run(inbox, closed, max(0, offset))

    @pos.app.post("/api/admin/storefront/inquiries/{key}")
    async def update_inquiry(key: str, request: Request):
        if denied():
            return response({"error":"Access denied."}, 403)
        return await run(review, key, (await json_object(request)).get("closed"))

    @pos.app.post("/api/admin/storefront/history")
    async def add_history(request: Request):
        if denied():
            return response({"error":"Access denied."}, 403)
        return await run(import_history, await json_object(request, 4*1024*1024))

    @pos.app.post("/api/admin/storefront/history/withdraw")
    async def withdraw_history(request: Request):
        if denied():
            return response({"error":"Access denied."}, 403)
        return await run(withdraw, await json_object(request))


def withdraw(pos, body):
    reference = field(body, "reference", 100)
    with closing(pos.get_rw()) as db, db:
        if not db.execute("DELETE FROM storefront_history WHERE reference=?", (reference,)).rowcount:
            raise ValueError("Imported reference not found.")
        pos.audit(db, "storefront_history", reference, "withdrawn", None, 1)
    return {"ok":True}
