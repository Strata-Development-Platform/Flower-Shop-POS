"""Correct a POS ticket's payment classification without rewriting money received."""
from contextlib import closing
import hashlib
import json

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import customer_accounts, financials, order_refunds, payment_types, staff
    from .request_payloads import json_object
else:
    import customer_accounts, financials, order_refunds, payment_types, staff
    from request_payloads import json_object


def snapshot(db, eid):
    order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    payments = [dict(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=? ORDER BY id", (eid,))]
    blocked = None
    if not order:
        raise ValueError("Order not found.")
    if order["source"] != "clone":
        blocked = "Imported payment evidence must be corrected through Accounting review."
    elif order["payment_method"] == "fsn-provider":
        blocked = "FSN processes this order’s payment. Review it in the Wire Service ledger."
    elif order_refunds.removed(db, eid) or financials.is_cancelled(order["status"], order["detail_status"]):
        blocked = "Payment types cannot be changed on removed or canceled tickets."
    elif financials.is_house({**dict(order), "payment_method": "cash", "payment_method_print": "Cash",
                             "house_account_due_date": None}):
        blocked = "House-account ticket references require Accounting review before changing billing."
    elif len(payments) > 1 or any(row["source"] != "clone" for row in payments):
        blocked = "This ticket has multiple or imported payments. Review the individual payments in Accounting."
    elif any(financials.cents(row["amount"]) is None or financials.cents(row["amount"]) < 0 for row in payments):
        blocked = "This ticket’s payment amount needs Accounting review before its type can change."
    elif (db.execute("SELECT 1 FROM invoice_collections WHERE entity_id=?", (eid,)).fetchone()
          or db.execute("SELECT 1 FROM invoice_adjustments WHERE entity_id=?", (eid,)).fetchone()):
        blocked = "This ticket has account collections. Review its payments in Accounting."
    elif db.execute("SELECT 1 FROM checkout_refunds r JOIN payments p ON p.id=r.payment_id WHERE p.entity_id=?", (eid,)).fetchone():
        blocked = "This ticket has refunds. Review its payment and refund history in Accounting."
    elif (financials.cents(order["total_refunded"]) or 0) != 0:
        blocked = "This ticket has refunds. Review its payment and refund history in Accounting."
    digest = hashlib.sha256(json.dumps({"order": dict(order), "payments": payments}, sort_keys=True).encode()).hexdigest()
    linked = customer_accounts.order_links(db).get(eid, order["customer_id"])
    buyer = customer_accounts.links(db).get(linked, linked)
    has_buyer = bool(buyer is not None and db.execute("SELECT 1 FROM customers WHERE customer_id=?", (buyer,)).fetchone())
    positive_payment = any((financials.cents(row["amount"]) or 0) > 0 for row in payments)
    header_paid = financials.cents(order["total_paid"])
    allow_house = has_buyer and not positive_payment and header_paid in (None, 0) and (
        (financials.cents(order["grand_total"]) or 0) > 0)
    return order, payments, {"digest": digest, "blocked": blocked,
        "method": payment_types.HOUSE if order["house_account_due_date"] else order["payment_method"],
        "label": payment_types.label(db, order["payment_method"]), "allow_house": allow_house,
        "has_payment": positive_payment or header_paid not in (None, 0), "buyer_id": buyer}


def correct(pos, eid, body):
    reason = body.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        return JSONResponse({"error": "Enter a correction reason of up to 500 characters."}, 400)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        order, payments, view = snapshot(db, eid)
        if view["blocked"]:
            return JSONResponse({"error": view["blocked"]}, 409)
        if body.get("digest") != view["digest"]:
            return JSONResponse({"error": "This ticket changed. Reload it before correcting the payment type."}, 409)
        try:
            method = payment_types.tender_code(body.get("method"))
            if method == payment_types.HOUSE:
                if not view["allow_house"]:
                    raise ValueError("House Account requires an unpaid ticket with a linked customer account.")
            else:
                method = payment_types.checkout_method(db, {"payment_method": method}, required=True)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        label = payment_types.label(db, method)
        due = order["house_account_due_date"]
        if method == payment_types.HOUSE:
            day = financials.date_text(order["created_at"], utc=True)
            if not day:
                return JSONResponse({"error": "Review the ticket date before charging a house account."}, 409)
            due = due or financials.net_30_due_date(day)
        else:
            due = None
        if (order["payment_method"], order["payment_method_print"], order["house_account_due_date"]) == (method, label, due):
            return {"ok": True, "unchanged": True}
        before = {"method": order["payment_method"], "label": order["payment_method_print"],
                  "house_account_due_date": order["house_account_due_date"]}
        # Preserve payment IDs, amounts, original evidence and collection dates/registers.
        if method != payment_types.HOUSE:
            for payment in payments:
                db.execute("UPDATE payments SET method=? WHERE id=?", (method, payment["id"]))
                pos.audit(db, "payments", payment["id"], "method", payment["method"], method)
        db.execute("UPDATE orders SET payment_method=?,payment_method_print=?,house_account_due_date=? WHERE entity_id=?",
                   (method, label, due, eid))
        if method == payment_types.HOUSE and order["customer_id"] != view["buyer_id"]:
            db.execute("UPDATE orders SET customer_id=? WHERE entity_id=?", (view["buyer_id"], eid))
            pos.audit(db, "orders", eid, "customer_id", order["customer_id"], view["buyer_id"])
        after = {"method": method, "label": label, "house_account_due_date": due, "reason": reason.strip()}
        pos.audit(db, "orders", eid, "payment_type_correction", json.dumps(before), json.dumps(after))
        db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,'clone')",
                   (eid, pos.now_iso(), "Payment type correction", f"{label}: {reason.strip()}", staff.actor()))
        pos.save_version(db, eid, staff.actor(), "payment_type_correction")
    return {"ok": True}


def install(pos):
    @pos.app.get("/api/order/{eid}/payment-type")
    async def order_payment_type_preview(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            _, _, view = snapshot(db, eid)
            types = payment_types.choices(db)
            types["rows"] = [row for row in types["rows"] if row["code"] != payment_types.HOUSE or view["allow_house"]]
        return {**view, "types": types}

    @pos.app.post("/api/order/{eid}/payment-type")
    async def order_payment_type_correct(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(correct, pos, eid, await json_object(request))
