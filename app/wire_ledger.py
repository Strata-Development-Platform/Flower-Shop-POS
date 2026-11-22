"""Accounting for deposits received from wire-service providers."""
from contextlib import closing
from datetime import datetime
import json
import re

from fastapi import Request

if __package__:
    from . import financials, fsn_orders, fsn_reference, staff
    from .request_payloads import json_object
else:
    import financials, fsn_orders, fsn_reference, staff
    from request_payloads import json_object

PROVIDERS = {"fsn": "Flower Shop Network"}
PAGE_SIZE = 50


def ledger(db, environment, page):
    total = db.execute("SELECT count(*) FROM fsn_orders WHERE environment=? AND state='accepted'", (environment,)).fetchone()[0]
    balances = [dict(row) for row in db.execute("""WITH receipts AS (
        SELECT order_id, sum(cents) AS received FROM fsn_settlements WHERE environment=? GROUP BY order_id
    ), wire AS (
        SELECT json_extract(details,'$.currency') AS currency, json_extract(details,'$.payout_cents') AS expected,
            coalesce(receipts.received,0) AS received
        FROM fsn_orders LEFT JOIN receipts USING(order_id) WHERE environment=? AND state='accepted'
    ) SELECT currency,sum(expected) AS payout_cents,sum(received) AS received_cents,
        sum(expected-received) AS remaining_known_cents, count(*)-count(expected) AS unknown_payouts
        FROM wire GROUP BY currency ORDER BY currency""", (environment, environment))]
    orders = db.execute("""SELECT f.order_id,f.details,f.entity_id,f.received_at,f.delivered_day,f.confirmed_at,
        o.increment_id AS reference FROM fsn_orders f LEFT JOIN orders o USING(entity_id)
        WHERE environment=? AND state='accepted' ORDER BY received_at DESC,order_id DESC LIMIT ? OFFSET ?""",
                        (environment, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
    receipts = {}
    for row in db.execute("""SELECT order_id,cents,received_on,reference FROM fsn_settlements
        WHERE environment=? AND order_id IN (SELECT value FROM json_each(?))
        ORDER BY received_on,recorded_at,request_key""", (environment, json.dumps([row["order_id"] for row in orders]))):
        receipts.setdefault(row["order_id"], []).append({key: row[key] for key in ("cents", "received_on", "reference")})
    rows = []
    for order in orders:
        details = json.loads(order["details"])
        payments = receipts.get(order["order_id"], [])
        received = sum(payment["cents"] for payment in payments)
        payout = details["payout_cents"]
        rows.append({
            **{key: order[key] for key in ("order_id", "entity_id", "reference", "received_at", "delivered_day", "confirmed_at")},
            **{key: details[key] for key in ("currency", "fill_cents", "payout_cents", "delivery_cents", "taxes", "discount_cents")},
            "received_cents": received, "remaining_cents": payout - received if payout is not None else None,
            "payments": payments, "split_percent": details.get("split_percent"),
            "provider_reference": fsn_reference.ledger_reference(db, order["entity_id"]) if order["entity_id"] else None,
        })
    wire_filter = "provider='fsn' AND environment=? AND state='sent'"
    outbound_total = db.execute(f"SELECT count(*) FROM wire_out_orders WHERE {wire_filter}", (environment,)).fetchone()[0]
    outbound = [dict(row) for row in db.execute(f"""SELECT pos_reference,entity_id,remote_id,remote_status,completed_on,
        fill_cents,charge_cents,currency FROM wire_out_orders WHERE {wire_filter}
        ORDER BY id DESC LIMIT ? OFFSET ?""", (environment, PAGE_SIZE, (page - 1) * PAGE_SIZE))]
    return {"provider": "fsn", "label": PROVIDERS["fsn"], "environment": environment, "rows": rows, "balances": balances,
            "outbound": outbound, "outbound_total": outbound_total,
            "total": total, "page": page, "page_size": PAGE_SIZE}


def install(pos):
    @pos.app.get("/api/accounting/wire-ledger")
    async def wire_ledger(request: Request, provider: str = "fsn", environment: str = "production", page: int = 1):
        if denied := await pos.guard(request):
            return denied
        if provider not in PROVIDERS or environment not in ("production", "development"):
            return fsn_orders.error("Choose an available wire service and environment.")
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            return ledger(db, environment, max(1, min(page, 1_000_000)))

    @pos.app.post("/api/accounting/wire-ledger/settlement")
    async def wire_settlement(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request)
        order_id, environment = body.get("order_id"), body.get("environment")
        key = body.get("request_key")
        amount = fsn_orders.cents(body.get("amount"))
        received_on = fsn_orders.day(body.get("received_on"))
        reference = body.get("reference")
        if (body.get("provider") != "fsn" or environment not in ("production", "development")
                or not fsn_orders.api_id(order_id) or not amount or not received_on
                or received_on > datetime.now(financials.SHOP_TIME).date().isoformat()
                or not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key)
                or not isinstance(reference, str) or not 1 <= len(reference.strip()) <= 150):
            return fsn_orders.error("Enter a positive settlement amount, the date received, and a deposit reference.")
        actor = staff.CURRENT.get()
        saved_values = (environment, str(order_id), amount, received_on, reference.strip(), actor.id)
        with closing(pos.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""SELECT environment,order_id,cents,received_on,reference,recorded_by
                FROM fsn_settlements WHERE request_key=?""", (key,)).fetchone()
            if existing:
                if tuple(existing) != saved_values:
                    return fsn_orders.error("This settlement reference has already been used.", 409)
                return {"ok": True}
            order = db.execute("SELECT state,details FROM fsn_orders WHERE environment=? AND order_id=?",
                               (environment, str(order_id))).fetchone()
            if not order or order["state"] != "accepted":
                return fsn_orders.error("The wire-service order is unavailable for settlement.", 404)
            if not json.loads(order["details"])["currency"]:
                return fsn_orders.error("The provider did not specify the deposit currency.", 409)
            db.execute("""INSERT INTO fsn_settlements
                (request_key,environment,order_id,cents,received_on,reference,recorded_by,recorded_at)
                VALUES (?,?,?,?,?,?,?,?)""", (key, *saved_values, pos.now_iso()))
            pos.audit(db, "fsn_settlements", key, "record", None, f"{environment}:{order_id}:{amount}")
        return {"ok": True}
