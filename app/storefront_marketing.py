"""First-party campaign labels and optional buyer review invitations.

Review consent belongs to one order. No previous orders are enrolled. A committed
claim is never retried automatically, even if a worker loses the relay response.
"""
import asyncio
from collections import defaultdict
from contextlib import closing
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import financials
else:
    import financials

SOURCES = """CREATE TABLE IF NOT EXISTS storefront_sources (
    request_key TEXT PRIMARY KEY, source TEXT NOT NULL, medium TEXT NOT NULL, campaign TEXT NOT NULL,
    consent TEXT NOT NULL, created INTEGER NOT NULL)"""
REVIEWS = """CREATE TABLE IF NOT EXISTS storefront_reviews (
    entity_id INTEGER PRIMARY KEY, reference TEXT NOT NULL, location_id INTEGER NOT NULL,
    channel TEXT NOT NULL, destination TEXT NOT NULL, contact_hash TEXT NOT NULL,
    token TEXT UNIQUE NOT NULL, state TEXT NOT NULL, created INTEGER NOT NULL, due INTEGER, updated INTEGER NOT NULL)"""
OPTOUTS = """CREATE TABLE IF NOT EXISTS storefront_review_optouts (
    contact_hash TEXT PRIMARY KEY, created INTEGER NOT NULL)"""

COMPLETE = {"taken/delivered", "delivered", "taken"}
EXCLUDE = re.compile(r"sympathy|funeral|condolence|bereavement|memorial|casket|standing spray|\burn\b", re.I)
CHANNELS = {("google", "cpc"), ("google", "organic"), ("google", "maps"), ("bing", "organic"),
            ("facebook", "social"), ("instagram", "social"), ("partner", "referral")}


def migrate(db):
    for statement in (SOURCES, REVIEWS, OPTOUTS):
        db.execute(statement)
    db.execute("CREATE INDEX IF NOT EXISTS idx_storefront_reviews_due ON storefront_reviews(state,due)")


def review_url(value):
    if not isinstance(value, str) or not value.isascii() or len(value) > 240 or re.search(r"[\\\s\x00-\x1f\x7f]", value):
        return ""
    try:
        url = urlsplit(value)
    except ValueError:
        return ""
    if url.scheme != "https":
        return ""
    if url.fragment:
        return ""
    if (url.netloc == "g.page" and not url.query and re.fullmatch(r"/r/[A-Za-z0-9_-]+/review/?", url.path)
            or url.netloc == "search.google.com" and url.path == "/local/writereview"
            and re.fullmatch("placeid=[A-Za-z0-9_-]+", url.query)):
        return value
    return ""


def published(db):
    row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def branch(data, location):
    return next((p for p in data.get("locations", []) if p.get("review_store") == str(location)
                 and review_url(p.get("review_url"))), None)


def sms_ready():
    return bool(re.fullmatch("AC[a-fA-F0-9]{32}", os.getenv("POS_REVIEW_TWILIO_SID", ""))
                and os.getenv("POS_REVIEW_TWILIO_TOKEN") and
                re.fullmatch(r"\+1\d{10}", os.getenv("POS_REVIEW_TWILIO_FROM", "")))


def capture(db, raw, key, location, now):
    # Attribution is independent of pricing, inventory and the signed payment snapshot.
    tags = raw.get("campaign_tags")
    consent = raw.get("review_consent")
    if not isinstance(tags, dict) and not consent:
        return
    data = published(db)
    shop = data.get("shop", {})
    source = medium = campaign = ""
    if shop.get("campaign_tracking") and isinstance(tags, dict):
        pair = (tags.get("source"), tags.get("medium"))
        if all(isinstance(k, str) for k in pair) and pair in CHANNELS:
            source, medium = pair
            # Only store our own campaign names. Never persist arbitrary query strings.
            codes = {"brand"} | {a["slug"] + "-" + suffix for a in data["areas"]
                                 if a.get("kind") == "town" for suffix in ("local", "delivery", "maps", "partner")}
            if isinstance(tags.get("campaign"), str) and tags["campaign"] in codes:
                campaign = tags["campaign"]
    if consent not in ("email", "sms") or not shop.get("review_" + consent) or not branch(data, location):
        consent = ""
    if source or consent:
        db.execute("INSERT INTO storefront_sources VALUES(?,?,?,?,?,?)", (key, source, medium, campaign, consent, now))


def sensitive(db, order):
    if EXCLUDE.search(order.get("occasion") or ""):
        return True
    return any(EXCLUDE.search((name or "") + " " + (category or "")) for name, category in
               db.execute("SELECT name,category FROM order_items WHERE entity_id=?", (order["entity_id"],)))


def destination_for(channel, value):
    if channel == "sms":
        digits = re.sub(r"[ ().+-]", "", value or "")
        if re.fullmatch(r"1?[2-9][0-9]{9}", digits):
            return "+1" + digits[-10:]
    elif channel == "email" and isinstance(value, str) and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        return value.lower()
    return ""


def enroll(db, eid, channel, address, now):
    destination = destination_for(channel, address)
    if not destination:
        return
    order = dict(db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone())
    data = published(db)
    if not data.get("shop", {}).get("review_" + channel) or not branch(data, order["selling_location_id"]):
        return
    if sensitive(db, order):
        return
    digest = hashlib.sha256(destination.encode()).hexdigest()
    if db.execute("SELECT 1 FROM storefront_review_optouts WHERE contact_hash=?", (digest,)).fetchone():
        return
    db.execute("""INSERT OR IGNORE INTO storefront_reviews VALUES(?,?,?,?,?,?,?,'waiting',?,NULL,?)""",
               (eid, order["increment_id"], order["selling_location_id"], channel, destination, digest,
                secrets.token_urlsafe(24), now, now))


def on_sale(db, eid, key, body, website):
    if website:
        row = db.execute("SELECT consent FROM storefront_sources WHERE request_key=?", (key,)).fetchone()
        channel = row[0] if row else ""
    else:
        channel = body.get("pos_review_consent")
    if channel in ("email", "sms"):
        enroll(db, eid, channel, body.get("sender_email" if channel == "email" else "sender_phone"), int(time.time()))


def receipt_url(db, order):
    if not order or order.get("account_payment") or not order.get("entity_id"):
        return ""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='storefront'").fetchone():
        return ""
    data = published(db)
    if not data.get("shop", {}).get("review_qr"):
        return ""
    place = branch(data, order.get("selling_location_id"))
    return place["review_url"] if place and not sensitive(db, order) else ""


def opt_out(db, token, now):
    match = db.execute("SELECT contact_hash FROM storefront_reviews WHERE token=?", (token,)).fetchone()
    if match:
        db.execute("INSERT OR IGNORE INTO storefront_review_optouts VALUES (?,?)", (match[0], now))
        db.execute("""UPDATE storefront_reviews SET state='opted out',destination='',updated=?
                      WHERE contact_hash=? AND state IN ('waiting','scheduled')""", (now, match[0]))


def completed(order):
    return (order.get("detail_status") or "").lower().strip() in COMPLETE


def claim(db, data, now):
    shop = data["shop"]
    for r in db.execute("""SELECT * FROM storefront_reviews WHERE state IN ('waiting','scheduled')
                            ORDER BY due IS NULL,due""").fetchall():
        eid = r["entity_id"]
        order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
        order = dict(order) if order else {}
        place = branch(data, r["location_id"])
        if (not place or not shop.get("review_" + r["channel"]) or not order or
                order["increment_id"] != r["reference"] or order["selling_location_id"] != r["location_id"] or
                financials.is_cancelled(order["status"], order["detail_status"]) or sensitive(db, order)
                or (financials.cents(order.get("total_refunded")) or 0) > 0
                or db.execute("SELECT 1 FROM payments p JOIN checkout_refunds f ON p.id=f.payment_id WHERE p.entity_id=?", (eid,)).fetchone()
                or db.execute("SELECT 1 FROM order_reversals WHERE entity_id=?", (eid,)).fetchone()
                or db.execute("SELECT 1 FROM storefront_review_optouts WHERE contact_hash=?", (r["contact_hash"],)).fetchone()):
            state, due = "skipped", None
        elif not completed(order):
            if r["state"] == "waiting":
                continue
            state, due = "waiting", None
        elif r["due"] is None:
            state, due = "scheduled", now + int(shop.get("review_delay") or "24") * 3600
        elif r["due"] > now:
            continue
        elif db.execute("""SELECT 1 FROM storefront_reviews WHERE contact_hash=? AND entity_id!=?
                           AND state IN ('claimed','submitted','unconfirmed') AND updated>?""",
                        (r["contact_hash"], eid, now-30*86400)).fetchone():
            state, due = "duplicate", None
        elif r["due"] < now - 7 * 86400:
            state, due = "expired", None
        else:
            state, due = "claimed", r["due"]
        db.execute("""UPDATE storefront_reviews SET state=?,due=?,updated=?,
                      destination=CASE WHEN ? IN ('scheduled','waiting') THEN destination ELSE '' END
                      WHERE entity_id=?""", (state, due, now, state, eid))
        if state == "claimed":
            return dict(r), place


def deliver(pos, row, place, origin):
    if __package__:
        from . import storefront_visitors
    else:
        import storefront_visitors
    stop = origin + "/review-preferences/" + row["token"]
    text = (f"Thank you for choosing {place['name']}. Please share your experience on Google.\n"
            f"{place['review_url']}\n\nStop review requests at {stop}")
    if row["channel"] == "email":
        email = storefront_visitors.email_of({"email": row["destination"]})
        storefront_visitors.send(pos, email, "How was your experience with our flower shop?", text)
    else:
        import requests
        if not sms_ready():
            raise ValueError("Configure the SMS provider.")
        sid = os.environ["POS_REVIEW_TWILIO_SID"]
        result = requests.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                               auth=(sid, os.environ["POS_REVIEW_TWILIO_TOKEN"]),
                               data={"From": os.environ["POS_REVIEW_TWILIO_FROM"], "To": row["destination"],
                                     "Body": text + " or reply STOP."}, timeout=10, allow_redirects=False)
        if result.status_code != 201:
            raise ValueError("SMS submission was not confirmed.")


def process(pos, now):
    if pos.DEMO_MODE:
        return
    with closing(pos.get_rw()) as db, db:
        if not db.execute("SELECT 1 FROM storefront_reviews WHERE state IN ('waiting','scheduled') LIMIT 1").fetchone():
            return
        db.execute("BEGIN IMMEDIATE")
        if not pos.storefront.live_enabled(db):
            return
        data = published(db)
        origin = data.get("shop", {}).get("website_url")
        if not origin or origin != pos.storefront.hosted_origin():
            return
        job = claim(db, data, now)
    if job:
        row, place = job
        try:
            deliver(pos, row, place, origin)
            state = "submitted"
        except Exception:
            pos.LOGGER.warning("Review delivery unconfirmed for order %s", row["entity_id"])
            state = "unconfirmed"
        with closing(pos.get_rw()) as db, db:
            db.execute("UPDATE storefront_reviews SET state=?,updated=? WHERE token=? AND state='claimed'",
                       (state, now, row["token"]))


async def run(pos):
    while True:
        try:
            await run_in_threadpool(process, pos, int(time.time()))
        except (sqlite3.Error, ValueError):
            pos.LOGGER.warning("Review processing unavailable.")
        await asyncio.sleep(60)


def report(pos):
    cutoff = int(time.time()) - 30 * 86400
    totals = defaultdict(lambda: {"accepted": 0, "completed": 0, "net_cents": 0})
    with closing(pos.get_db()) as db:
        # One decision per request. Aggregate the refunds before joining to avoid counting a sale twice.
        rows = db.execute("""SELECT s.amount_cents,t.source,t.medium,t.campaign,o.status,o.detail_status,
            o.total_refunded, (SELECT sum(f.cents) FROM checkout_refunds f JOIN payments p ON p.id=f.payment_id
                               WHERE p.entity_id=o.entity_id) AS returns
            FROM storefront_payment_sessions s
            JOIN web_order_decisions d ON d.source='card' AND d.request_key=s.request_key AND d.status='accepted'
            JOIN orders o ON o.entity_id=d.order_id
            LEFT JOIN storefront_sources t ON t.request_key=s.request_key
            WHERE s.environment='production' AND s.created>=?
            AND NOT EXISTS (SELECT 1 FROM order_reversals r WHERE r.entity_id=o.entity_id)""", (cutoff,))
        for row in rows:
            if financials.is_cancelled(row["status"], row["detail_status"]):
                continue
            key = " / ".join(filter(None, (row["source"], row["medium"], row["campaign"]))) or "Unattributed"
            counts = totals[key]
            counts["accepted"] += 1
            if completed(dict(row)):
                refund = max(row["returns"] or 0, financials.cents(row["total_refunded"]) or 0)
                counts["completed"] += 1
                counts["net_cents"] += max(0, row["amount_cents"] - refund)
        history = [dict(r) for r in db.execute("""SELECT reference,channel,state,due,updated
                       FROM storefront_reviews ORDER BY updated DESC LIMIT 100""")]
        return {"sales": [{"label": k, **v} for k, v in sorted(totals.items())],
                "history": history, "sms_ready": sms_ready()}


def install(pos, site):
    @pos.app.api_route("/review-preferences/{token}", methods=["GET", "POST"], include_in_schema=False)
    async def preferences(token: str, request: Request):
        headers = {"Cache-Control": "private, no-store", "X-Robots-Tag": "noindex, nofollow",
                   "Referrer-Policy": "no-referrer", "Content-Security-Policy": "default-src 'none'; form-action 'self'; frame-ancestors 'none'"}
        if not site.public_request(request) or pos.DEMO_MODE or not re.fullmatch("[a-zA-Z0-9_-]{32}", token):
            return HTMLResponse("Unavailable", 404, headers=headers)
        if request.method == "POST":
            def withdraw():
                with closing(pos.get_rw()) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    opt_out(db, token, int(time.time()))
            await run_in_threadpool(withdraw)
            text = "<p>Your review request preferences have been updated.</p>"
        else:
            text = '<form method="post"><button>Stop future review requests</button></form>'
        return HTMLResponse('<!doctype html><html lang="en"><title>Review preferences</title>'
                            '<meta name="viewport" content="width=device-width"><h1>Review preferences</h1>'
                            + text + '</html>', headers=headers)
