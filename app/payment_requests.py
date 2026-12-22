"""Email payment requests. The email preview is read-only and binds the document,
recipient and collection terms. Live balances always come from the POS ledger.
"""

import asyncio
import hmac
import json
import logging
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
from html import escape
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import (
        financials,
        network_access,
        print_documents,
        receivables,
        staff,
        statement_email,
        storefront_payments,
    )
    from .request_payloads import STANDARD_JSON_LIMIT, json_object
else:
    import financials
    import network_access
    import print_documents
    import receivables
    import staff
    import statement_email
    import storefront_payments
    from request_payloads import STANDARD_JSON_LIMIT, json_object

REQUESTS = """CREATE TABLE IF NOT EXISTS payment_requests (
    id TEXT PRIMARY KEY, target TEXT NOT NULL, location INTEGER NOT NULL, issuer INTEGER NOT NULL,
    recipient TEXT NOT NULL, kind TEXT NOT NULL, cap INTEGER NOT NULL, paid INTEGER NOT NULL DEFAULT 0,
    options TEXT NOT NULL, revision TEXT NOT NULL, origin TEXT NOT NULL, merchant TEXT NOT NULL,
    created TEXT NOT NULL, due TEXT NOT NULL, expires TEXT NOT NULL, state TEXT NOT NULL,
    viewed TEXT, batch TEXT, document TEXT, pending TEXT, issue TEXT, last_sent TEXT)"""
POSTINGS = """CREATE TABLE IF NOT EXISTS request_payments (
    checkout_key TEXT PRIMARY KEY, request_id TEXT NOT NULL, amount INTEGER NOT NULL,
    fee INTEGER NOT NULL, tax INTEGER NOT NULL, details TEXT NOT NULL, signer TEXT,
    agreed_at TEXT, posted TEXT, ledger_key TEXT)"""
CONFIG = """CREATE TABLE IF NOT EXISTS payment_request_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), origin TEXT NOT NULL, merchant TEXT NOT NULL,
    enabled INTEGER NOT NULL, days INTEGER NOT NULL, partial INTEGER NOT NULL,
    statements INTEGER NOT NULL)"""


def migrate(db):
    for sql in (REQUESTS, POSTINGS, CONFIG):
        db.execute(sql)
    db.execute("CREATE INDEX IF NOT EXISTS requests_by_target ON payment_requests(target,state)")
    db.execute("CREATE INDEX IF NOT EXISTS requests_by_due ON payment_requests(state,due)")
    db.execute("CREATE INDEX IF NOT EXISTS requests_by_payment ON request_payments(request_id)")


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def today(pos, db, location):
    return datetime.now(ZoneInfo(pos.read_settings(db, location=location)["time_zone"])).date()


def settings(db):
    row = db.execute("SELECT * FROM payment_request_settings WHERE id=1").fetchone()
    return dict(row) if row else dict(origin="", merchant="", enabled=0, days=30, partial=1, statements=0)


def gateway(pos, db, origin=None):
    cfg = settings(db)
    if (
        not cfg["enabled"]
        or pos.DEMO_MODE
        or (origin is not None and origin != cfg["origin"])
        or not network_access.invoice_payment_links_allowed(
            network_access.mode(pos.read_settings(db)), "https"
        )
    ):
        raise ValueError("Online payment requests are disabled for this shop or address.")
    if not pos.cardpointe_storefront_enabled():
        raise ValueError("Enable production online card payments before requesting payment.")
    ident = storefront_payments.payment_identity(pos, "production")
    if cfg["merchant"] != digest(ident):
        raise ValueError("The payment processor changed. Review payment request settings.")
    return cfg, ident


def can_manage(user, target, location):
    if target.startswith("proposal:"):
        return user.location in (location, None) and (
            user.admin
            or (
                user.location == location
                and user.allows("events", location)
                and user.allows("sell", location)
            )
        )
    return staff.authorized(user, "company_receivables")


def proposal(pos, db, target):
    pid = int(target.split(":")[1])
    row = db.execute("SELECT * FROM proposals WHERE entity_id=?", (pid,)).fetchone()
    if not row or row["status"] == 200:
        raise ValueError("This proposal is no longer available.")
    p = dict(row)
    if p["primary_customer_id"] and pos.cardpointe_test_accounts.is_test_account(
        db, p["primary_customer_id"]
    ):
        raise ValueError("Test customers cannot receive live payment requests.")
    contract = pos.proposal_contract(db, row)
    sections, items = pos.read_proposal_items(db, pid)
    images = pos.proposal_images.list_images(db, pid, client=True)
    # Deposits and balance payments change totals, not the agreed scope.
    source = pos.proposal_contracts.render(
        {**p, "total_paid_amount": 0},
        contract,
        sections,
        items,
        pos.read_settings(db, branding=True, location=p["location_id"] or 1),
        images=images,
    )
    revision = digest(
        [
            p["primary_customer_id"],
            p["location_id"],
            contract,
            print_documents.proposal_pdf_source(db, pid, source),
        ]
    )
    return p, contract, revision


def proposal_balance(db, p, contract, kind):
    balance = max(
        0, (financials.cents(p["grand_total"]) or 0) - (financials.cents(p["total_paid_amount"]) or 0)
    )
    if kind == "payment":
        return balance, True
    dep = contract.get("deposit")
    if not dep or dep["kind"] != kind:
        raise ValueError("Save the requested deposit or retainer on the proposal first.")
    paid = db.execute(
        "SELECT coalesce(sum(round(amount*100)),0) FROM proposal_payments WHERE proposal_id=? AND kind=?",
        (p["entity_id"], kind),
    ).fetchone()[0]
    remaining = max(0, dep["amount_cents"] - int(paid))
    applies = bool(dep.get("apply_to_total"))
    return (min(remaining, balance) if applies else remaining), applies


def account(pos, db, target, report=None):
    report = report or receivables.Receivables(db, financials.OrderLedger(db))
    cid = target.removeprefix("customer:")
    found = pos.request_account_invoices(report, cid)
    if (
        not found
        or found[1] != target
        or (cid.isdigit() and pos.cardpointe_test_accounts.is_test_account(db, int(cid)))
    ):
        raise ValueError("Review this account before requesting online payment.")
    invoices = found[2]
    due = max(0, found[3]["open_balance"] - sum(r["open_balance"] for r in report.late_fees.get(target, ())))
    eligible = [
        dict(entity_id=i["entity_id"], reference=str(i["increment_id"]), cents=i["open_balance"])
        for i in invoices
        if i["open_balance"] > 0 and not pos.order_removal.pending(db, i["entity_id"])
    ]
    return eligible, min(sum(i["cents"] for i in eligible), due)


def available(pos, db, r):
    options = json.loads(r["options"])
    invoices = []
    applies = True
    if r["target"].startswith("proposal:"):
        p, contract, revision = proposal(pos, db, r["target"])
        if revision != r["revision"]:
            raise ValueError("The proposal has changed. Request a new email from the shop.")
        due, applies = proposal_balance(db, p, contract, r["kind"])
    else:
        current, due = account(pos, db, r["target"])
        # Never add new invoices to an already issued payment link.
        limits = options["invoices"]
        invoices = [
            {**i, "cents": min(i["cents"], limits[str(i["entity_id"])])}
            for i in current
            if str(i["entity_id"]) in limits
        ]
        due = min(due, sum(i["cents"] for i in invoices))
    return max(0, min(r["cap"] - r["paid"], due)), invoices, applies


def dollars(cents):
    return f"${cents / 100:,.2f}"


def token(pos, r):
    proof = hmac.digest(
        pos.SECRET,
        ("payment-request/v1/" + r["id"] + "/" + r["origin"] + "/" + r["merchant"]).encode(),
        "sha256",
    )
    return r["id"] + "." + proof.hex()


def link(pos, r):
    return r["origin"] + "/pay-request#" + token(pos, r)


def find(db, ident):
    row = db.execute("SELECT * FROM payment_requests WHERE id=?", (ident,)).fetchone()
    if not row:
        raise ValueError("This request is unavailable.")
    return dict(row)


def checked(pos, db, secret, origin):
    if not isinstance(secret, str) or not re.fullmatch(r"[a-f0-9]{32}\.[a-f0-9]{64}", secret):
        raise ValueError("Invalid payment link.")
    r = find(db, secret[:32])
    if not hmac.compare_digest(token(pos, r), secret) or r["origin"] != origin:
        raise ValueError("Invalid payment link.")
    cfg, ident = gateway(pos, db, origin)
    if (
        cfg["merchant"] != r["merchant"]
        or r["state"] not in ("active", "paid")
        or today(pos, db, r["location"]).isoformat() > r["expires"]
    ):
        raise ValueError("This payment link has expired or is no longer active.")
    return r, ident


def request_name(r):
    if r["target"].startswith("proposal:"):
        return "Proposal #" + r["target"].split(":")[1] + " · " + r["kind"].capitalize()
    return "House account statement"


def decorate(pos, db, r, message, amount):
    opts = json.loads(r["options"])
    shop = pos.read_settings(db, location=r["location"]).get("shop_name") or "Your florist"
    url = link(pos, r)
    name = request_name(r)
    if opts["private"]:
        message._pos_pdf_source = None
        message._pos_pdf_filename = None
        message["X-POS-Payment-Only"] = "1"
        message._pos_additional_pdfs = []
        text = f"{shop} has requested a payment."
    elif r["target"].startswith("proposal:"):
        text = f"{shop} has prepared a proposal for your event. Please see the attached PDF."
    else:
        text = f"{shop} has prepared your house account statement. Please see the attached PDF."
    if opts["schedule"]:
        text += "\nInstallment schedule\n" + "\n".join(
            f"{i['date']}   {dollars(i['cents'])}" for i in opts["schedule"]
        )
    if opts["accept"]:
        text += "\nReview the proposal and confirm your acceptance when paying."
    intro = f"{name} · {dollars(amount)} requested before any card fees. Link valid through {r['expires']}."
    message.clear_content()
    message.set_content(text + "\n\n" + intro + "\n\nReview and pay online\n" + url)
    message.add_alternative(
        '<div style="font:16px/1.6 Arial;color:#243c34;max-width:580px"><p>'
        + escape(text).replace("\n", "<br>")
        + "</p><p>"
        + escape(intro)
        + '</p><a style="display:inline-block;background:#185544;color:white;padding:12px 22px;border-radius:6px;text-decoration:none" href="'
        + escape(url)
        + '">Review and pay online</a></div>',
        subtype="html",
    )


def plans(pos, db, body, preview, messages):
    opts = body.get("payment_request")
    if not isinstance(opts, dict) or body.get("document") not in (None, "proposal"):
        raise ValueError("Use a statement or proposal to request payment.")
    cfg, _ = gateway(pos, db)
    user = staff.CURRENT.get()
    is_event = body.get("document") == "proposal"
    kind = opts.get("kind", "payment")
    if kind not in (("payment", "deposit", "retainer") if is_event else ("payment",)):
        raise ValueError("Choose the payment to request.")
    flags = {k: opts.get(k, False) for k in ("partial", "waive", "private", "accept")}
    if (
        any(type(v) is not bool for v in flags.values())
        or flags["accept"]
        and (kind == "payment" or flags["private"] or flags["partial"])
    ):
        raise ValueError("Acceptance requires a complete deposit or retainer with the proposal attached.")
    if flags["private"] and body.get("include_unpaid_invoices"):
        raise ValueError("Turn off invoice attachments for a payment-only request.")
    schedule = opts.get("schedule", [])
    fixed = opts.get("cents")
    if fixed is not None and (type(fixed) is not int or fixed <= 0 or kind != "payment" or len(preview) != 1):
        raise ValueError("Enter a positive amount for one customer.")
    if (
        not isinstance(schedule, list)
        or len(schedule) > 24
        or schedule
        and (not is_event or fixed is not None or kind != "payment" or flags["partial"])
    ):
        raise ValueError("Use up to 24 fixed installments for a proposal balance.")
    report = None if is_event else receivables.Receivables(db, financials.OrderLedger(db))
    results = []
    for contact, msg in messages:
        target = contact["account_key"]
        if is_event:
            p, contract, revision = proposal(pos, db, target)
            location = p["location_id"] or 1
            due, _ = proposal_balance(db, p, contract, kind)
            if flags["accept"] and p["status"] == 110:
                raise ValueError("A completed event cannot be confirmed again.")
            invoices = {}
            if flags["accept"] and (
                not contact.get("account_email")
                or contact["email"].casefold() != contact["account_email"].casefold()
            ):
                raise ValueError("Send proposal acceptance to the customer on the proposal.")
        else:
            location = user.location or 1
            rows, due = account(pos, db, target, report)
            invoices = {str(i["entity_id"]): i["cents"] for i in rows}
            revision = digest(invoices)
        if not can_manage(user, target, location):
            raise ValueError("Payment permission is required at the selling location.")
        if due <= 0:
            contact["reason"] = "No payable balance."
            continue
        day = today(pos, db, location)
        amounts = schedule or [dict(date=day.isoformat(), cents=fixed or due)]
        total = 0
        previous = None
        for part in amounts:
            if (
                not isinstance(part, dict)
                or set(part) != {"date", "cents"}
                or type(part["cents"]) is not int
                or not 0 < part["cents"] <= 999999999
                or not isinstance(part["date"], str)
            ):
                raise ValueError("Enter a date and positive amount for each installment.")
            when = date.fromisoformat(part["date"])
            if when < day or when > day + timedelta(days=3650) or previous and when <= previous:
                raise ValueError("Use increasing installment dates starting today or later.")
            previous = when
            total += part["cents"]
            if total > due:
                raise ValueError("The request exceeds the remaining balance.")
            r = dict(
                target=target,
                location=location,
                issuer=user.id,
                recipient=contact["email"],
                kind=kind,
                cap=part["cents"],
                options=json.dumps(dict(**flags, invoices=invoices, schedule=schedule), sort_keys=True),
                revision=revision,
                origin=cfg["origin"],
                merchant=cfg["merchant"],
                due=when.isoformat(),
                expires=(when + timedelta(days=cfg["days"])).isoformat(),
                state="active" if when == day else "scheduled",
            )
            results.append((r, contact, msg))
        contact["payment_summary"] = (
            f"{dollars(total)} · "
            + (f"{len(schedule)} scheduled installments" if schedule else kind)
            + (" · card fee waived" if flags["waive"] else "")
        )
    if not results:
        raise ValueError("No selected document has an eligible payment balance and recipient.")
    return results


def issue(pos, db, plans, batch):
    queued = []
    for values, contact, msg in plans:
        r = dict(**values, id=secrets.token_hex(16), created=pos.now_iso())
        if r["state"] == "active":
            decorate(pos, db, r, msg, r["cap"])
            r.update(batch=batch, document=msg._pos_pdf_source, last_sent=pos.now_iso())
            queued.append((contact, msg))
        db.execute(
            f"INSERT INTO payment_requests({','.join(r)}) VALUES({','.join('?' for _ in r)})",
            tuple(r.values()),
        )
        pos.audit(db, "payment_requests", r["id"], r["state"], None, r["target"])
    if not queued:
        r, contact, msg = plans[0]
        opts = json.loads(r["options"])
        if opts["private"]:
            msg._pos_pdf_source = None
            msg._pos_pdf_filename = None
            msg["X-POS-Payment-Only"] = "1"
            msg._pos_additional_pdfs = []
        msg.set_content(
            "Your florist has prepared this payment schedule. You will receive a separate payment link on each date. Your card will not be charged automatically.\n\n"
            + "\n".join(f"{i['date']}   {dollars(i['cents'])}" for i in opts["schedule"])
        )
        queued.append((contact, msg))
    return queued


def resend(pos, db, r):
    cfg, _ = gateway(pos, db)
    day = today(pos, db, r["location"]).isoformat()
    if (
        cfg["origin"] != r["origin"]
        or cfg["merchant"] != r["merchant"]
        or r["state"] not in ("scheduled", "active")
        or r["pending"]
        or not r["due"] <= day <= r["expires"]
    ):
        raise ValueError("This request cannot be sent. Check the dates, processor and payment status.")
    amount, _, _ = available(pos, db, r)
    if r["state"] == "scheduled":
        issuer = db.execute("SELECT * FROM staff_accounts WHERE id=? AND active", (r["issuer"],)).fetchone()
        grants = set()
        for grant in db.execute(
            "SELECT grant_name FROM staff_locations WHERE staff_id=? AND location_id=?",
            (r["issuer"], r["location"]),
        ):
            grants.update(staff.ROLE_PERMISSIONS.get(grant[0], {grant[0]}))
        if not issuer or (
            issuer["company_role"] not in ("owner", "admin") and not {"events", "sell"} <= grants
        ):
            raise ValueError("Review the issuing employee's payment permissions.")
    if not amount:
        db.execute("UPDATE payment_requests SET state='settled' WHERE id=?", (r["id"],))
        return
    shop = pos.read_settings(db)
    relay, _ = statement_email.configuration(pos, shop)
    label = request_name(r)
    contact = dict(account_key=r["target"], email=r["recipient"])
    message, _ = statement_email.customer_message(shop, relay, contact, label)
    message._pos_additional_pdfs = []
    message._pos_pdf_source = r["document"]
    message._pos_pdf_filename = "statement.pdf"
    if r["target"].startswith("proposal:"):
        pid = int(r["target"].split(":")[1])
        _, messages, _ = statement_email.prepare_proposal(
            pos, db, dict(proposal_id=pid, document="proposal"), shop, relay, r["recipient"]
        )
        _, message = messages[0]
    decorate(pos, db, r, message, amount)
    key = secrets.token_hex(16)
    statement_email.enqueue_request(
        pos, db, key, r["issuer"], digest([r["id"], key]), relay, [(contact, message)]
    )
    db.execute(
        """UPDATE payment_requests SET state='active',batch=?,last_sent=?,issue=NULL,document=?
        WHERE id=?""",
        (key, pos.now_iso(), message._pos_pdf_source, r["id"]),
    )
    pos.audit(db, "payment_requests", r["id"], "email_queued", None, key, actor="payment-requests")


def tick(pos):
    if pos.DEMO_MODE:
        return
    with closing(pos.get_db()) as db:
        if not settings(db)["enabled"] or not pos.cardpointe_storefront_enabled():
            return
        scheduled = [
            row[0]
            for row in db.execute(
                "SELECT id FROM payment_requests WHERE state='scheduled' AND due<=? ORDER BY due LIMIT 25",
                ((date.today() + timedelta(days=1)).isoformat(),),
            )
        ]
    for ident in scheduled:
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            r = find(db, ident)
            if r["state"] != "scheduled" or r["due"] > today(pos, db, r["location"]).isoformat():
                continue
            if db.execute(
                "SELECT 1 FROM payment_requests WHERE target=? AND pending IS NOT NULL", (r["target"],)
            ).fetchone():
                continue
            db.execute("SAVEPOINT installment")
            try:
                resend(pos, db, r)
            except (ValueError, OSError):
                db.execute("ROLLBACK TO installment")
                db.execute(
                    "UPDATE payment_requests SET state='review',issue='Review delivery settings, dates and the proposal before retrying.' WHERE id=?",
                    (ident,),
                )
            db.execute("RELEASE installment")


async def run(pos):
    while True:
        await asyncio.sleep(60)
        try:
            await run_in_threadpool(tick, pos)
        except Exception:
            logging.getLogger(__name__).exception("Payment request schedule could not be advanced")


def dashboard(pos, db, user, origin, secure, summary=False):
    cfg = settings(db)
    ok = secure and pos.cardpointe_storefront_enabled()
    active = bool(
        ok
        and cfg["enabled"]
        and cfg["merchant"] == digest(storefront_payments.payment_identity(pos, "production"))
    )
    result = dict(
        eligible=ok,
        active=active,
        admin=user.admin,
        enabled=bool(cfg["enabled"]),
        days=cfg["days"],
        partial=bool(cfg["partial"]),
        statements=bool(cfg["statements"]),
        origin=cfg["origin"] or origin,
        accounts=staff.authorized(user, "company_receivables"),
        events=user.admin or user.allows("events") and user.allows("sell"),
        today=today(pos, db, user.location or 1).isoformat(),
    )
    if not (result["accounts"] or result["events"]):
        raise ValueError("Payment permission is required.")
    if summary:
        result["latest"] = db.execute(
            """SELECT max(p.posted) FROM request_payments p JOIN payment_requests r ON r.id=p.request_id
            WHERE (r.target LIKE 'proposal:%' AND ? AND (? IS NULL OR r.location=?))
            OR (r.target NOT LIKE 'proposal:%' AND ?)""",
            (result["events"], user.location, user.location, result["accounts"]),
        ).fetchone()[0]
        return result
    items = []
    for row in db.execute("""SELECT r.id,target,location,recipient,kind,cap,paid,due,expires,r.state,viewed,pending,issue,
            last_sent,options,q.state mail FROM payment_requests r LEFT JOIN smtp_email_queue q
            ON q.request_key=r.batch AND q.account_key=r.target ORDER BY r.created DESC,r.rowid DESC"""):
        if not can_manage(user, row["target"], row["location"]):
            continue
        item = dict(row)
        opts = json.loads(item.pop("options"))
        item["waived"] = opts["waive"]
        item["private"] = opts["private"]
        item["label"] = request_name(item)
        if item["pending"]:
            item["state"] = "needs review"
        elif item["state"] == "active":
            if item["expires"] < today(pos, db, item["location"]).isoformat():
                item["state"] = "expired"
            elif item["paid"]:
                item["state"] = "partially paid"
            elif item["viewed"]:
                item["state"] = "viewed"
            else:
                item["state"] = item["mail"] or "sent"
        item["payments"] = [
            dict(x)
            for x in db.execute(
                """SELECT amount,fee,tax,signer,agreed_at,posted,ledger_key
            FROM request_payments WHERE request_id=? AND posted IS NOT NULL ORDER BY posted""",
                (item["id"],),
            )
        ]
        items.append(item)
    result["items"] = items
    return result


def manage(pos, db, user, origin, secure, body):
    action = body.get("action")
    if action == "settings":
        if not user.admin or pos.DEMO_MODE:
            raise ValueError("Administrator required.")
        cfg = settings(db)
        if type(body.get("enabled")) is not bool:
            raise ValueError("Choose whether to enable payment links.")
        if not body["enabled"]:
            db.execute("UPDATE payment_request_settings SET enabled=0")
        else:
            if (
                not secure
                or not pos.cardpointe_storefront_enabled()
                or body.get("origin") != origin
                or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", origin)
            ):
                raise ValueError("Confirm the public HTTPS address and enable online card payments first.")
            if (
                type(body.get("days")) is not int
                or not 1 <= body["days"] <= 365
                or any(type(body.get(k)) is not bool for k in ("partial", "statements"))
            ):
                raise ValueError("Choose payment settings and an expiration of 1–365 days.")
            if not statement_email.available(pos, pos.read_settings(db)):
                raise ValueError("Configure outgoing email in shop settings first.")
            db.execute(
                "INSERT OR REPLACE INTO payment_request_settings VALUES(1,?,?,1,?,?,?)",
                (
                    origin,
                    digest(storefront_payments.payment_identity(pos, "production")),
                    body["days"],
                    body["partial"],
                    body["statements"],
                ),
            )
        pos.audit(db, "payment_request_settings", 1, "enabled", cfg["enabled"], body["enabled"])
        return {"ok": True}
    r = find(db, body.get("id") if isinstance(body.get("id"), str) else "")
    if not can_manage(user, r["target"], r["location"]):
        raise ValueError("Payment permission is required.")
    if r["pending"] or r["state"] not in ("scheduled", "active", "review"):
        raise ValueError("This payment request is closed or pending review.")
    if action == "cancel":
        db.execute("UPDATE payment_requests SET state='cancelled' WHERE id=?", (r["id"],))
    elif action == "expires":
        expires = date.fromisoformat(str(body.get("date")))
        if (
            not max(today(pos, db, r["location"]), date.fromisoformat(r["due"]))
            <= expires
            <= date.fromisoformat(r["due"]) + timedelta(days=365)
        ):
            raise ValueError("Choose a valid date within one year of the request.")
        db.execute("UPDATE payment_requests SET expires=? WHERE id=?", (expires.isoformat(), r["id"]))
    elif action == "resend":
        if not secure:
            raise ValueError("HTTPS required.")
        if r["state"] == "review":
            r.update(state="scheduled", issuer=user.id)
        elif r["state"] == "active":
            if db.execute(
                "SELECT 1 FROM smtp_email_queue WHERE request_key=? AND account_key=? AND state IN ('sending','queued')",
                (r["batch"], r["target"]),
            ).fetchone():
                raise ValueError("The previous email is still queued.")
        resend(pos, db, r)
    elif action == "copy":
        if not secure:
            raise ValueError("HTTPS required.")
        checked(pos, db, token(pos, r), r["origin"])
        if not available(pos, db, r)[0]:
            raise ValueError("No payment remains.")
        pos.audit(db, "payment_requests", r["id"], "copied", None, None)
        return dict(url=link(pos, r))
    else:
        raise ValueError("Unknown request action.")
    pos.audit(db, "payment_requests", r["id"], action, None, body.get("date"))
    return dict(ok=True)


def install(pos):
    if __package__:
        from . import request_checkout
    else:
        import request_checkout

    @pos.app.get("/api/payment-requests")
    async def payment_request_list(request: Request, summary: bool = False):
        if denied := await pos.guard(request):
            return denied
        user = staff.CURRENT.get()

        def read():
            with closing(pos.get_db()) as db:
                return dashboard(
                    pos,
                    db,
                    user,
                    str(request.base_url).rstrip("/"),
                    network_access.invoice_payment_links_allowed(
                        request.state.access_mode, request.url.scheme
                    ),
                    summary,
                )

        try:
            return await run_in_threadpool(read)
        except (ValueError, OSError):
            return JSONResponse({"error": "Payment requests are unavailable."}, 403)

    @pos.app.post("/api/payment-requests")
    async def payment_request_manage(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, STANDARD_JSON_LIMIT)
        user = staff.CURRENT.get()

        def save():
            with closing(pos.get_rw()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                return manage(
                    pos,
                    db,
                    user,
                    str(request.base_url).rstrip("/"),
                    network_access.invoice_payment_links_allowed(
                        request.state.access_mode, request.url.scheme
                    ),
                    body,
                )

        try:
            if body.get("action") == "verify":
                return await run_in_threadpool(request_checkout.verify, pos, user, body.get("id"))
            return await run_in_threadpool(save)
        except (ValueError, OSError) as e:
            return JSONResponse(
                {"error": str(e) if isinstance(e, ValueError) else "Processor busy. Try again."}, 409
            )

    @pos.app.get("/pay-request")
    async def payment_request_page(request: Request):
        if pos.DEMO_MODE or not network_access.invoice_payment_links_allowed(
            request.state.access_mode, request.url.scheme
        ):
            return Response(status_code=403)
        return FileResponse(
            pos.APP / "static" / "pay-request.html",
            headers={
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src data:; frame-src https://*.cardconnect.com",
            },
        )

    @pos.app.post("/api/pay-request")
    async def payment_request_checkout(request: Request):
        origin = str(request.base_url).rstrip("/")
        if (
            pos.DEMO_MODE
            or request.headers.get("origin") != origin
            or not network_access.invoice_payment_links_allowed(request.state.access_mode, request.url.scheme)
        ):
            return JSONResponse({"error": "Use the shop's secure payment page."}, 403)
        body = await json_object(request, 32768)
        try:
            return await run_in_threadpool(request_checkout.public, pos, origin, body)
        except (ValueError, ArithmeticError, LookupError, sqlite3.Error, OSError):
            return JSONResponse(
                {
                    "error": "Payment could not be confirmed. Refresh to check the balance or contact the shop before retrying."
                },
                409,
            )
