"""Edit POS line items while preserving received tender and account evidence."""
from contextlib import closing
from decimal import DecimalException
from hashlib import sha256
import json
import re

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import financials, order_pricing as pricing, order_refunds, receivables, staff
    from .request_payloads import json_object
else:
    import financials, order_pricing as pricing, order_refunds, receivables, staff
    from request_payloads import json_object

TEXT_FIELDS = {"name": 400, "variant": 2000, "category": 120, "sku": 120, "product_id": 120}
MONEY_FIELDS = ("qty", "price", "discount")


def snapshot(pos, db, eid):
    row = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    if not row:
        raise ValueError("Order not found.")
    order = dict(row)
    items = [dict(row) for row in db.execute("SELECT * FROM order_items WHERE entity_id=? ORDER BY line_no,id", (eid,))]
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    evidence = {table: [dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE entity_id=?", (eid,))] if table in tables else []
                for table in ("payments", "invoice_collections", "invoice_adjustments", "imported_payment_activity", "order_edit_balances")}
    blocked = None
    if order_refunds.removed(db, eid) or financials.is_cancelled(order["status"], order["detail_status"]):
        blocked = "Canceled or removed orders cannot be edited."
    wire = pos.wire_out.row_for(db, eid)
    if wire and pos.wire_out.state_for(wire) in ("sending", "uncertain"):
        blocked = "Finish verifying the FSN send before editing this order."
    money_reason = None
    house = financials.is_house(order) and str(order.get("order_type") or "").strip().casefold() not in financials.ACCOUNT_PAYMENT_TYPES
    if order["payment_method"] == "write_off":
        money_reason = "The authorized shop write-off value is locked; use Accounting review for corrections."
    elif order["payment_method"] == "fsn-provider" or wire and wire["state"] != "ready":
        money_reason = "Provider-confirmed amounts are locked. These text changes update the POS copy only."
    elif not house:
        if order["source"] != "clone":
            money_reason = "Imported financial records use Accounting review. Descriptions can still be corrected."
        elif any(financials.cents(order[key]) not in (None, 0) for key in ("total_paid", "total_refunded")):
            money_reason = "A tender payment or refund has been recorded. Financial amounts are locked."
        elif any(financials.cents(row["amount"]) not in (0,) for row in evidence["payments"]):
            money_reason = "A payment has been recorded. Financial amounts are locked."
        elif any(evidence[table] for table in ("invoice_collections", "invoice_adjustments", "imported_payment_activity")):
            money_reason = "Account payment or adjustment evidence is recorded. Financial amounts are locked."
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='late_fee_assessments'").fetchone() and db.execute(
            'SELECT 1 FROM late_fee_assessments WHERE fee_entity_id=?', (eid,)).fetchone():
        money_reason = "Manage late-fee amounts and removals in Accounting → Late fees."
    charges = {}
    if money_reason is None:
        settings = pos.read_settings(db, location=order["selling_location_id"] or 1)
        saved_rate = str(order["report_tax_rate"] or "").strip()
        match = re.fullmatch(r"(?:Default\s*-\s*)?(\d+(?:\.\d+)?)\s*%?", saved_rate, re.I)
        rate = pricing.rate(match[1] if match else "0" if saved_rate.casefold() == "tax exempt" else settings.get("tax_rate", "0"), "Tax rate")
        delivery = pricing.amount(order["delivery_charge"], "Delivery")
        tax_delivery = str(settings.get("tax_delivery", "0")) in pricing.TRUE_VALUES
        if delivery and rate:
            item_tax = sum((pricing.amount(item["tax"], "Item tax") for item in items if not item["voided"]), pricing.ZERO)
            without_delivery = item_tax + pricing.cents(pricing.amount(order["wire_out_fee"], "Wire fee") * rate / 100)
            if financials.cents(order["tax"]) == financials.cents(without_delivery):
                tax_delivery = False
            elif financials.cents(order["tax"]) == financials.cents(without_delivery + pricing.cents(delivery * rate / 100)):
                tax_delivery = True
        discounts = sum((pricing.amount(item["discount"], "Item discount") for item in items if not item["voided"]), pricing.ZERO)
        order_discount = max(pricing.amount(abs(order["pos_discount"] or 0), "Discount") - discounts, pricing.ZERO)
        charges = {"delivery_charge": str(delivery), "wire_out_fee": str(pricing.amount(order["wire_out_fee"], "Wire fee")),
                   "tips": str(pricing.amount(order["tips"], "Tips")), "discount_total": str(order_discount),
                   "tax_rate": str(rate), "tax_delivery": tax_delivery}
    digest = sha256(json.dumps([order, items, evidence, dict(wire) if wire else None], sort_keys=True).encode()).hexdigest()
    return {"digest": digest, "blocked": blocked, "pricing_locked": money_reason,
            "items": [{key: item.get(key) for key in ("line_no", *TEXT_FIELDS, *MONEY_FIELDS)} for item in items if not item["voided"]],
            "charges": charges}, order, items


def evaluate(pos, db, eid, body):
    try:
        if body.keys() - {"digest", "reason", "items", "charges"}:
            raise ValueError("Choose supported order editing fields.")
        view, order, stored = snapshot(pos, db, eid)
        if view["blocked"]:
            return JSONResponse({"error": view["blocked"]}, 409)
        if body.get("digest") != view["digest"]:
            return JSONResponse({"error": "The order or its payments changed. Reopen the editor before saving."}, 409)
        values = body.get("items")
        if not isinstance(values, list) or not 1 <= len(values) <= 200:
            raise ValueError("Keep between 1 and 200 order items.")
        original = {item["line_no"]: item for item in stored if not item["voided"]}
        seen, normalized = set(), []
        for item in values:
            if not isinstance(item, dict) or item.keys() - {"line_no", *TEXT_FIELDS, *MONEY_FIELDS}:
                raise ValueError("Choose supported item fields.")
            line = item.get("line_no")
            if line is not None and (type(line) is not int or line not in original or line in seen):
                raise ValueError("The item list changed. Reopen the order editor.")
            if line is not None:
                seen.add(line)
            text = {}
            for key, limit in TEXT_FIELDS.items():
                value = item.get(key) or ""
                if not isinstance(value, str) or len(value) > limit or "\0" in value:
                    raise ValueError(f"Enter valid item {key} text.")
                if key == "name" and not value.strip():
                    raise ValueError("Each item needs a description.")
                text[key] = value
            if view["pricing_locked"]:
                if line is None or any(key in item for key in MONEY_FIELDS):
                    return JSONResponse({"error": view["pricing_locked"]}, 409)
            else:
                text.update({key: item.get(key, original.get(line, {}).get(key, 1 if key == "qty" else 0)) for key in MONEY_FIELDS})
            normalized.append({"line_no": line, **text})
        if view["pricing_locked"] and (seen != set(original) or "charges" in body):
            return JSONResponse({"error": view["pricing_locked"]}, 409)
        priced = None
        if not view["pricing_locked"]:
            charges = body.get("charges")
            if not isinstance(charges, dict) or charges.keys() != view["charges"].keys() or type(charges["tax_delivery"]) is not bool:
                raise ValueError("Review the delivery, fees, discount and tax settings.")
            priced = pricing.price_order(normalized, tax_rate=pricing.rate(charges["tax_rate"], "Tax rate"),
                tax_delivery=charges["tax_delivery"], delivery=pricing.amount(charges["delivery_charge"], "Delivery"),
                wire_fee=pricing.amount(charges["wire_out_fee"], "Wire fee"), tips=pricing.amount(charges["tips"], "Tips"),
                order_discount=pricing.amount(charges["discount_total"], "Order discount"), payment=None, credit_fee_rate=pricing.ZERO)
            if len(priced.lines) != len(normalized) or any(line.quantity <= 0 for line in priced.lines):
                raise ValueError("Each item needs a positive quantity.")
            limit = pos.read_settings(db, location=order["selling_location_id"] or 1).get("manager_discount_limit")
            if limit and not staff.CURRENT.get().admin and priced.discount > pricing.amount(limit, "Manager discount limit"):
                return JSONResponse({"error": "This discount exceeds the manager limit."}, 403)
    except (ValueError, TypeError, DecimalException) as exc:
        return JSONResponse({"error": str(exc)}, 400)
    return view, order, stored, normalized, priced


def save(pos, eid, body):
    reason = body.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        return JSONResponse({"error": "Enter an edit reason of up to 500 characters."}, 400)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        evaluated = evaluate(pos, db, eid, body)
        if isinstance(evaluated, JSONResponse):
            return evaluated
        view, order, stored, normalized, priced = evaluated
        house_before = None
        if priced and financials.is_house(order):
            report = receivables.Receivables(db, financials.OrderLedger(db, entity_id=eid))
            house_before = report.invoice(eid)
            if (house_before and house_before["open_balance"] is None and order["source"] == "clone"
                    and eid not in report.edited_balances and report.ledger.entries[eid]["due"] is not None
                    and not report.ledger.entries[eid]["refund"]):
                house_before = {**house_before, "open_balance": report.ledger.entries[eid]["due"]
                                - house_before["collected"] - house_before["written_off"]}
        seen = {item["line_no"] for item in normalized if item["line_no"] is not None}
        accounting_before = financials.OrderLedger(db, entity_id=eid).entries[eid] if priced is None else None
        pos.save_version(db, eid, staff.actor(), "before_order_edit")
        next_line = max((item["line_no"] for item in stored), default=0) + 1
        if priced:
            # Keep the full prior copy in versions/audit instead of leaving voided
            # rows that would make the receivable classify as a review exception.
            for item in stored:
                if item["line_no"] not in seen or item["voided"]:
                    db.execute("DELETE FROM order_items WHERE id=?", (item["id"],))
                    pos.audit(db, "order_items", f"{eid}:{item['line_no']}", "removed_by_order_edit", json.dumps(item), reason.strip())
        for index, item in enumerate(normalized):
            line = item["line_no"]
            if line is None:
                line, next_line = next_line, next_line + 1
                db.execute("INSERT INTO order_items(entity_id,line_no,source) VALUES(?,?,'clone')", (eid, line))
            fields = {key: item[key] or None for key in TEXT_FIELDS}
            fields["name"] = item["name"]
            if priced:
                price = priced.lines[index]
                fields.update(qty=float(price.quantity), price=float(price.price), subtotal=float(price.subtotal),
                              discount=float(price.discount), tax=float(price.tax), row_total=float(price.total))
            db.execute("UPDATE order_items SET " + ",".join(key + "=?" for key in fields) + " WHERE entity_id=? AND line_no=?",
                       (*fields.values(), eid, line))
        if priced:
            changes = {"subtotal": float(priced.subtotal), "delivery_charge": float(priced.delivery), "wire_out_fee": float(priced.wire_fee),
                       "tips": float(priced.tips), "pos_discount": -float(priced.discount) if priced.discount else None,
                       "cc_fee": 0, "tax": float(priced.tax), "report_tax_rate": str(priced.tax_rate),
                       "grand_total": float(priced.total), "base_grand_total": float(priced.total)}
            db.execute("UPDATE orders SET " + ",".join(key + "=?" for key in changes) + " WHERE entity_id=?", (*changes.values(), eid))
            exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='receivable_reviews'").fetchone()
            review = db.execute("SELECT * FROM receivable_reviews WHERE entity_id=?", (eid,)).fetchone() if exists else None
            if review:
                pos.audit(db, "receivable_reviews", eid, "superseded_by_order_edit", json.dumps(dict(review)), reason.strip())
                db.execute("DELETE FROM receivable_reviews WHERE entity_id=?", (eid,))
        if priced and financials.is_house(order):
            balance = None
            if house_before and house_before["open_balance"] is not None:
                # Store the revised charge basis, before collections/write-offs.
                # All received tender, refunds and collection allocations remain intact.
                balance = (house_before["open_balance"] + house_before["collected"] + house_before["written_off"]
                           + financials.cents(priced.total) - house_before["invoice_total"])
            previous_balance = db.execute("SELECT balance_cents FROM order_edit_balances WHERE entity_id=?", (eid,)).fetchone()
            pos.audit(db, "order_edit_balances", eid, "pricing_balance", str(previous_balance[0]) if previous_balance else None,
                      json.dumps({"balance_cents": balance, "reason": reason.strip()}))
            db.execute("""INSERT INTO order_edit_balances(entity_id,balance_cents,updated_at) VALUES(?,?,?)
                ON CONFLICT(entity_id) DO UPDATE SET balance_cents=excluded.balance_cents,updated_at=excluded.updated_at""",
                       (eid, balance, pos.now_iso()))
        if accounting_before is not None:
            after = financials.OrderLedger(db, entity_id=eid).entries[eid]
            if any(after[key] != accounting_before[key] for key in ("kind", "invoice_total", "tax", "paid", "refund", "due", "house")):
                db.rollback()
                return JSONResponse({"error": "These descriptions would change the accounting classification. Keep the payment classification unchanged."}, 409)
        db.execute("UPDATE orders SET updated_at=?,ticket_printed='No',printed_on='No' WHERE entity_id=?", (pos.now_iso(), eid))
        pos.audit(db, "orders", eid, "edited_items_and_pricing", json.dumps({"items": stored, "grand_total": order["grand_total"]}),
                  json.dumps({"items": normalized, "total": str(priced.total) if priced else "unchanged", "reason": reason.strip()}))
        db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES(?,?,?,?,?,'clone')",
                   (eid, pos.now_iso(), "Order edited", reason.strip(), staff.actor()))
        pos.save_version(db, eid, staff.actor(), "order_edit")
    return {"ok": True, "pricing_updated": priced is not None}


def install(pos):
    @pos.app.get("/api/order/{eid}/edit")
    async def order_edit_preview(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            try:
                return snapshot(pos, db, eid)[0]
            except (ValueError, DecimalException) as exc:
                return JSONResponse({"error": str(exc)}, 400)

    @pos.app.post("/api/order/{eid}/edit/quote")
    async def order_edit_quote(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await json_object(request, 131072)
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            result = evaluate(pos, db, eid, body)
            if isinstance(result, JSONResponse):
                return result
            priced = result[-1]
            if priced is None:
                return {"pricing_locked": True}
            return {"subtotal": float(priced.subtotal), "discount": float(priced.discount), "tax": float(priced.tax),
                    "grand_total": float(priced.total), "delivery": float(priced.delivery), "wire_fee": float(priced.wire_fee), "tips": float(priced.tips)}

    @pos.app.post("/api/order/{eid}/edit")
    async def order_edit_save(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(save, pos, eid, await json_object(request, 131072))
