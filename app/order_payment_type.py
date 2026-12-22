"""Correct a POS ticket's payment classification without rewriting money received."""
from contextlib import closing
import hashlib
import json
import re
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import gateway_checkout, gateway_attempts, cardpointe_execution, customer_accounts, financials, order_refunds, payment_types, receivables, staff
    from .request_payloads import json_object
else:
    import gateway_checkout, gateway_attempts, cardpointe_execution, customer_accounts, financials, order_refunds, payment_types, receivables, staff
    from request_payloads import json_object


def snapshot(db, eid):
    order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    payments = [dict(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=? ORDER BY id", (eid,))]
    blocked = None
    if not order:
        raise ValueError("Order not found.")
    cod = order["payment_method"] == payment_types.COD
    if order["source"] != "clone":
        blocked = "Imported payment evidence must be corrected through Accounting review."
    elif not cod and gateway_checkout.linked_order(db, eid):
        blocked = "Gateway-linked payments cannot be reclassified. Review the processor transaction first."
    elif order["payment_method"] == payment_types.SPLIT:
        blocked = "Use Split Payment to collect the remaining balance."
    elif order["payment_method"] == payment_types.WRITE_OFF:
        blocked = "Shop write-offs are non-cash order classifications. Review the original audit record."
    elif order["payment_method"] == "fsn-provider":
        blocked = "FSN processes this order’s payment. Review it in the Wire Service ledger."
    elif order_refunds.removed(db, eid) or financials.is_cancelled(order["status"], order["detail_status"]):
        blocked = "Payment types cannot be changed on removed or canceled tickets."
    elif financials.is_house({**dict(order), "payment_method": "cash", "payment_method_print": "Cash",
                             "house_account_due_date": None}):
        blocked = "House-account ticket references require Accounting review before changing billing."
    elif (not cod and len(payments) > 1) or any(row["source"] != "clone" for row in payments):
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
    linked = customer_accounts.order_links(db).get(eid, order["customer_id"])
    buyer = customer_accounts.links(db).get(linked, linked)
    digest = hashlib.sha256(json.dumps({"order": dict(order), "payments": payments, "buyer": buyer}, sort_keys=True).encode()).hexdigest()
    has_buyer = bool(buyer is not None and db.execute("SELECT 1 FROM customers WHERE customer_id=?", (buyer,)).fetchone())
    positive_payment = any((financials.cents(row["amount"]) or 0) > 0 for row in payments)
    header_paid = financials.cents(order["total_paid"])
    allow_house = not cod and not order["is_draft"] and has_buyer and not positive_payment and header_paid in (None, 0) and (
        (financials.cents(order["grand_total"]) or 0) > 0)
    buyer_row = db.execute("SELECT name FROM customers WHERE customer_id=?", (buyer,)).fetchone() if has_buyer else None
    ledger = financials.OrderLedger(db, entity_id=eid)
    entry = ledger.entries[eid]
    payable = (not blocked and not order["is_draft"] and not entry["house"] and entry["kind"] == "Invoice" and entry["included"]
               and not entry["flags"] and entry["due"] is not None and entry["due"] > 0)
    return order, payments, {"digest": digest, "blocked": blocked, "cod":cod,
        "can_mark_paid": bool(payable), "due_cents": entry["due"],
        "buyer_name": buyer_row["name"] if buyer_row else None,
        "account_key": customer_accounts.account_key(buyer) if has_buyer else None,
        "method": payment_types.HOUSE if order["house_account_due_date"] else order["payment_method"],
        "label": payment_types.label(db, order["payment_method"]), "allow_house": allow_house,
        "has_payment": positive_payment or header_paid not in (None, 0), "buyer_id": buyer,
        "check_number": next((row["check_number"] for row in payments if row["check_number"]), None)}


def pending_card(db, eid):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='order_card_corrections'").fetchone():
        return None
    row = db.execute("""SELECT c.*, g.id AS attempt_id, g.status, g.actor, g.environment, g.amount_cents
        FROM order_card_corrections c JOIN gateway_payment_attempts g ON g.checkout_key=c.checkout_key
        WHERE c.entity_id=? AND g.status IN ('pending','sending','uncertain','review','approved')
        AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=g.id)
        AND NOT EXISTS (SELECT 1 FROM gateway_reversals v WHERE v.attempt_id=g.id
            AND v.status='verified' AND v.amount_cents=g.amount_cents)
        ORDER BY g.created_at LIMIT 1""", (eid,)).fetchone()
    return dict(row) if row else None


def card_mode(pos):
    if getattr(pos, "cardpointe_pos_sandbox_enabled", lambda: False)():
        return "uat"
    if getattr(pos, "cardpointe_pos_production_enabled", lambda: False)():
        return "production"
    return None


def card_context(eid, body, user, amount):
    return gateway_checkout.context_digest(
        {"kind": "existing-ticket-payment", "entity_id": eid,
         "digest": body["digest"], "reason": body["reason"], "request_key": body["request_key"]},
        staff_id=user.id, location_id=user.location, register_id=user.register, amount_cents=amount)


def receipt_amount(view, body):
    amount=body.get("received_cents")
    if amount is None:
        return view["due_cents"]
    if not view["cod"] or type(amount) is not int or not 0<amount<=view["due_cents"]:
        raise ValueError("Enter a positive COD payment no greater than the remaining balance.")
    return amount


def card_balance(pos, db, eid, body, mode, user):
    order, _, view = snapshot(db, eid)
    if view["blocked"] or not view["can_mark_paid"] or view["digest"] != body["digest"]:
        raise ValueError("The reviewed ticket balance changed or is not eligible for payment.")
    if pos.order_removal.pending(db, eid) or pos.wire_out.row_for(db, eid):
        raise ValueError("Resolve the pending removal or Wire-Out before processing this ticket.")
    if not user.location or not user.register or not db.execute(
            "SELECT 1 FROM registers WHERE id=? AND location_id=? AND active=1",
            (user.register, user.location)).fetchone():
        raise ValueError("Select an active selling register.")
    if (order["selling_location_id"] or 1) != user.location:
        raise ValueError("Select the ticket's selling location.")
    test_order = db.execute("""SELECT 1 FROM cardpointe_test_account_orders t JOIN orders o
        ON o.entity_id=t.entity_id AND o.customer_id=t.customer_id WHERE t.entity_id=?""", (eid,)).fetchone()
    if mode == "uat" and (not test_order or not pos.cardpointe_test_accounts.is_test_account(db, order["customer_id"])):
        raise ValueError("Sandbox payments require an existing ticket for a dedicated sandbox test account.")
    if mode == "production" and test_order:
        raise ValueError("Do not charge a real card on a sandbox ticket.")
    payment_types.validate_tender(db, "credit_card")
    return receipt_amount(view,body)


def processor_view(pos, db, eid, view, user):
    prior = pending_card(db, eid)
    if prior:
        mode = prior["environment"]
        if not pos.cardpointe_pos_attempt_allowed(db, prior["attempt_id"], checkout_key=prior["checkout_key"],
                environment=mode, actor=str(user.id), location=user.location, register=user.register,
                kind="order", allow_pending=True):
            return None, {"reference": prior["checkout_key"], "blocked": True}
        config = pos.cardpointe_settings.read(pos.CARDPOINTE_CONFIG, mode)
        return {"site": config["site"], "mode": mode, "name": "CardPointe"}, {
            "reference": prior["checkout_key"], "digest": prior["digest"], "reason": prior["reason"],
            "status": prior["status"], "amount_cents": prior["amount_cents"],
            "can_resume": prior["status"] != "pending" or card_mode(pos) == mode}
    mode = card_mode(pos)
    if not mode or not view["can_mark_paid"]:
        return None, None
    try:
        card_balance(pos, db, eid, {"digest": view["digest"]}, mode, user)
        config = pos.cardpointe_settings.read(pos.CARDPOINTE_CONFIG, mode)
        if config:
            return {"site": config["site"], "mode": mode, "name": "CardPointe"}, None
    except (ValueError, OSError, sqlite3.Error):
        pass
    return None, None


def charge_card(pos, eid, payload):
    if set(payload) - {"received_cents"} != {"request_key", "digest", "reason", "token", "expiry"}:
        return JSONResponse({"error": "Send a reviewed ticket and hosted card token."}, 400)
    key, digest, reason, token, expiry = (payload[k] for k in ("request_key", "digest", "reason", "token", "expiry"))
    if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key)
            or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500):
        return JSONResponse({"error": "Review the ticket balance and enter a correction reason."}, 400)
    if (token is not None or expiry is not None) and (
            not isinstance(token, str) or not re.fullmatch(r"9[0-9]{15}", token)
            or not isinstance(expiry, str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}", expiry)):
        return JSONResponse({"error": "Use secure hosted card entry."}, 400)
    body = {"request_key": key, "digest": digest, "reason": reason.strip()}
    if "received_cents" in payload: body["received_cents"]=payload["received_cents"]
    user = staff.CURRENT.get()
    try:
        with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG):
            with closing(pos.get_rw()) as db:
                saved = db.execute("SELECT * FROM order_card_corrections WHERE checkout_key=?", (key,)).fetchone()
                rows = db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=?", (key,)).fetchall()
                if len(rows) > 1 or bool(rows) != bool(saved):
                    raise ValueError("Payment reference belongs to a different operation.")
                attempt = gateway_attempts.get(db, rows[0][0]) if rows else None
                if attempt:
                    if tuple(saved[k] for k in ("entity_id", "digest", "reason")) != (eid, digest, reason.strip()):
                        raise ValueError("This payment reference belongs to a different ticket or review.")
                    if "received_cents" in body and body["received_cents"]!=attempt["amount_cents"]:
                        raise ValueError("The amount differs from the original card payment.")
                    mode = attempt["environment"]
                    if attempt["status"] == "declined":
                        return JSONResponse({"error": "Card declined. Review the ticket before retrying.",
                                             "code": "card_declined"}, 409)
                    if not pos.cardpointe_pos_attempt_allowed(db, attempt["id"], checkout_key=key,
                            environment=mode, actor=str(user.id), location=user.location, register=user.register,
                            kind="order", allow_pending=True):
                        raise ValueError("Original payment identity is not available for this register.")
                    if attempt["context_hash"] != card_context(eid, body, user, attempt["amount_cents"]):
                        raise ValueError("Original ticket payment context differs.")
                    if attempt["status"] == "posted":
                        _, _, current = snapshot(db, eid)
                        if current["cod"]:
                            return {"ok": True, "marked_paid": current["due_cents"] == 0, "replayed": True,
                                    "payment_recorded": True, "remaining_cents": current["due_cents"]}
                        return {"ok": True, "marked_paid": True, "replayed": True}
                else:
                    mode = card_mode(pos)
                    if not mode or token is None:
                        return JSONResponse({"error": "Integrated card payments are not enabled for this ticket."}, 403)
                credentials = pos.cardpointe_settings.read(pos.CARDPOINTE_CONFIG, mode)
                if not credentials or credentials["site"].lower().endswith("-uat") != (mode == "uat"):
                    raise ValueError("Original gateway credentials are unavailable.")
                gateway = pos.cardpointe.CardPointe(**credentials)
                if attempt and attempt["merchant"] != gateway.merchant_id:
                    raise ValueError("Original gateway merchant changed.")
                if not attempt:
                    amount = card_balance(pos, db, eid, body, mode, user)
                    preflight = {"checkout_key": key, "amount_cents": amount,
                                 "context_hash": card_context(eid, body, user, amount)}
                    def reserve(connection, stamp):
                        if pending_card(connection, eid):
                            raise ValueError("Recover the existing card payment on this ticket first.")
                        if card_balance(pos, connection, eid, body, mode, user) != amount:
                            raise ValueError("Ticket balance changed.")
                        pos.cardpointe_pos_record(connection, preflight, gateway, actor=str(user.id),
                            kind="order", created_at=stamp, environment=mode)
                        connection.execute("INSERT INTO order_card_corrections VALUES(?,?,?,?)",
                                           (key, eid, digest, reason.strip()))
                    reserve_attempt = gateway_attempts.reserve_uat if mode == "uat" else gateway_attempts.reserve_production
                    attempt = reserve_attempt(db, checkout_key=key, merchant=gateway.merchant_id,
                        amount_cents=amount, actor=str(user.id), context_hash=preflight["context_hash"], on_reserve=reserve)
                if attempt["status"] == "pending":
                    if token is None or card_mode(pos) != mode:
                        raise ValueError("Resume the original card entry while the same payment mode is enabled.")
                    if card_balance(pos, db, eid, body, mode, user) != attempt["amount_cents"]:
                        raise ValueError("The ticket balance changed before card entry.")
                    attempt = cardpointe_execution.execute(db, gateway, attempt["id"], token=token, expiry=expiry, environment=mode)
                elif attempt["status"] in ("sending", "uncertain", "review"):
                    attempt = gateway_attempts.recover_interrupted_sender(db, attempt["id"])
                    attempt = cardpointe_execution.reconcile(db, gateway, attempt["id"], environment=mode)
                if attempt["status"] == "declined":
                    return JSONResponse({"error": "Card declined. Review the ticket before retrying.", "code": "card_declined"}, 409)
                if attempt["status"] != "approved":
                    raise ValueError("Payment needs verification.")
            result = correct(pos, eid, {**body, "method": "credit_card", "mark_paid": True},
                             approved_attempt=attempt["id"], gateway_environment=mode)
            if isinstance(result, JSONResponse):
                raise ValueError("The approved payment could not be applied to the original ticket.")
            return result
    except (ValueError, LookupError, OSError, sqlite3.Error, KeyError, TypeError):
        return JSONResponse({"error": "Card payment not confirmed or not posted. Reload this ticket to review the original reference before collecting another payment.",
                             "reference": key}, 409)


def correct(pos, eid, body, *, approved_attempt=None, gateway_environment=None):
    reason = body.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        return JSONResponse({"error": "Enter a correction reason of up to 500 characters."}, 400)
    mark_paid = body.get("mark_paid", False)
    if type(mark_paid) is not bool:
        return JSONResponse({"error": "Choose whether payment has been received."}, 400)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if pos.order_removal.pending(db,eid):
            return JSONResponse({'error':'Complete or cancel the pending removal before changing billing.'},409)
        order, payments, view = snapshot(db, eid)
        prior = pending_card(db, eid)
        if prior and prior["attempt_id"] != approved_attempt:
            return JSONResponse({"error": "Resolve this ticket's existing card payment before changing its payment type."}, 409)
        if view["blocked"]:
            return JSONResponse({"error": view["blocked"]}, 409)
        if body.get("digest") != view["digest"]:
            return JSONResponse({"error": "This ticket changed. Reload it before correcting the payment type."}, 409)
        try:
            method = payment_types.tender_code(body.get("method"))
            if method in (payment_types.COD, payment_types.WRITE_OFF):
                raise ValueError("Select an actual tender; this is a non-payment order classification.")
            check_number = payment_types.check_number(body.get("check_number"), method)
            if method == payment_types.HOUSE:
                if not view["allow_house"]:
                    raise ValueError("House Account requires an unpaid ticket with a linked customer account.")
            else:
                method = payment_types.checkout_method(db, {"payment_method": method}, required=True)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if view["cod"] and not mark_paid:
            return JSONResponse({"error":"Collect a payment without changing the COD order classification."},409)
        if mark_paid:
            if method in (payment_types.HOUSE,payment_types.COD) or not view["can_mark_paid"]:
                return JSONResponse({"error": "Only a confirmed unpaid sale can be marked paid. Collect house-account payments from House accounts due using Apply payment."}, 409)
            try:
                amount=receipt_amount(view,body)
                payment_types.validate_tender(db,method)
            except ValueError as exc:
                return JSONResponse({"error":str(exc)},400)
            if approved_attempt:
                if method != "credit_card" or not prior or prior["attempt_id"] != approved_attempt:
                    raise ValueError("Verified original card attempt required.")
                user = staff.CURRENT.get()
                amount = card_balance(pos, db, eid, body, gateway_environment, user)
                gateway_checkout.validate_approved(db, approved_attempt, checkout_key=body["request_key"],
                    actor=str(user.id), context_hash=card_context(eid, body, user, amount),
                    amount_cents=amount, environment=gateway_environment)
            elif method == "credit_card":
                if getattr(pos, "cardpointe_environment", lambda: "production")() == "uat" and body.get("external_card_confirmed") is not True:
                    return JSONResponse({"error": "Use verified sandbox card processing or confirm an actual external terminal payment."}, 409)
                if (getattr(pos, "cardpointe_pos_production_enabled", lambda: False)()
                        or getattr(pos, "cardpointe_production_enabled", lambda: False)()):
                    allowed = (getattr(pos, "cardpointe_pos_production_enabled", lambda: False)()
                               or pos.cardpointe_activation_status()["allow_external"])
                    if not allowed or body.get("external_card_confirmed") is not True:
                        return JSONResponse({"error": "Confirm an explicitly permitted external payment or use integrated processing."}, 409)
                if getattr(pos, "cardpointe_pos_unresolved", lambda *args: [])(db, str(staff.CURRENT.get().id)):
                    return JSONResponse({"error": "Resolve the earlier card payment before recording offline credit."}, 409)
            if not db.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active=1",
                              (staff.CURRENT.get().register, staff.CURRENT.get().location)).fetchone():
                return JSONResponse({"error": "Select an active register before recording payment."}, 400)
        cash = {}
        if mark_paid:
            try:
                cash = pos.cash_tender.quote(method, amount, body.get('cash_received'))
                pos.wire_out.payment_check(pos, db, eid)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
        label = payment_types.label(db, method)
        due = order["house_account_due_date"]
        if method == payment_types.HOUSE:
            relay=pos.wire_out.row_for(db,eid)
            if relay and relay['state']!='sent':
                try:
                    pos.wire_out.require_house_confirmation(db,eid,body.get('wire_house_confirmation'),customer_id=view['buyer_id'])
                    pos.wire_out.validate_payment(pos,db,eid)
                except ValueError as exc:
                    return JSONResponse({'error':str(exc)},409)
            day = financials.date_text(order["created_at"], utc=True)
            if not day:
                return JSONResponse({"error": "Review the ticket date before charging a house account."}, 409)
            due = due or financials.net_30_due_date(day)
        else:
            due = None
        unchanged = (order["payment_method"], order["payment_method_print"], order["house_account_due_date"]) == (method, label, due)
        before = {"method": order["payment_method"], "label": order["payment_method_print"],
                  "house_account_due_date": order["house_account_due_date"]}
        # Only a type correction reclassifies a receipt. Collecting the remaining
        # balance is a new payment, which can use a different tender.
        if not mark_paid and not view["cod"] and method != payment_types.HOUSE and not approved_attempt:
            for payment in payments:
                reference = check_number if "check_number" in body else payment["check_number"]
                db.execute("UPDATE payments SET method=?,check_number=? WHERE id=?", (method, reference, payment["id"]))
                if reference != payment["check_number"]:
                    pos.audit(db, "payments", payment["id"], "check_number", payment["check_number"], reference)
                pos.audit(db, "payments", payment["id"], "method", payment["method"], method)
        if not view["cod"]:
            db.execute("UPDATE orders SET payment_method=?,payment_method_print=?,house_account_due_date=? WHERE entity_id=?",
                       (method, label, due, eid))
        if method == payment_types.HOUSE and order["customer_id"] != view["buyer_id"]:
            db.execute("UPDATE orders SET customer_id=? WHERE entity_id=?", (view["buyer_id"], eid))
            pos.audit(db, "orders", eid, "customer_id", order["customer_id"], view["buyer_id"])
        if mark_paid:
            entry = financials.OrderLedger(db, entity_id=eid).entries[eid]
            paid_at = pos.now_iso()
            payment_id = db.execute("""INSERT INTO payments(entity_id,method,amount,note,source,collection_location_id,register_id,paid_at,check_number)
                VALUES (?,?,?,?,'clone',?,?,?,?)""", (eid, method, amount / 100, reason.strip(),
                    staff.CURRENT.get().location, staff.CURRENT.get().register, paid_at, check_number)).lastrowid
            if approved_attempt:
                user = staff.CURRENT.get()
                gateway_checkout.bind_payment(db, approved_attempt, payment_id=payment_id, entity_id=eid,
                    context_hash=card_context(eid, body, user, amount), checkout_key=body["request_key"],
                    actor=str(user.id), location_id=user.location, register_id=user.register,
                    amount_cents=amount, environment=gateway_environment)
            pos.cash_tender.save(db, 'payments', payment_id, cash)
            db.execute("UPDATE orders SET total_paid=? WHERE entity_id=?", ((entry["paid"] + amount) / 100, eid))
            pos.audit(db, "payments", payment_id, "ticket_payment_received", None,
                      json.dumps({"entity_id": eid, "cents": amount, "method": method, "paid_at": paid_at, "reason": reason.strip(), "check_number": check_number}))
            if gateway_environment in (None, "production"):
                pos.payment_receipts.queue(pos, db, event=f"order:{eid}:{payment_id}",
                    location=staff.CURRENT.get().location, method=method, cents=amount,
                    reference=f"Order #{order['increment_id']}", customer_id=view["buyer_id"], email=order["customer_email"])
        if method == payment_types.HOUSE:
            # Prove the invoice is billable on the actual account before committing any correction.
            report = receivables.Receivables(db, financials.OrderLedger(db, entity_id=eid))
            invoice = report.invoice(eid)
            if not invoice or invoice["account_key"] != view["account_key"] or invoice["open_balance"] != view["due_cents"]:
                db.rollback()
                return JSONResponse({"error": "This ticket cannot be added to the customer’s statement. Review its buyer and balance in Accounting."}, 409)
        wire_queued=False
        if method==payment_types.HOUSE and pos.wire_out.row_for(db,eid):
            try:
                wire_queued=pos.wire_out.authorize_house_send(pos,db,eid,body.get('wire_house_confirmation'))
            except ValueError as exc:
                db.rollback()
                return JSONResponse({'error':str(exc)},409)
        if unchanged and not mark_paid and all(
                "check_number" not in body or payment["check_number"] == check_number for payment in payments):
            return {"ok": True, "unchanged": True, "account_key": view["account_key"], "buyer_name": view["buyer_name"],
                    "house_charged": method == payment_types.HOUSE,"wire_out_queued":wire_queued}
        after = {"method": order["payment_method"] if view["cod"] else method, "label": order["payment_method_print"] if view["cod"] else label, "house_account_due_date": due, "reason": reason.strip()}
        pos.audit(db, "orders", eid, "payment_type_correction", json.dumps(before), json.dumps(after))
        db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,'clone')",
                   (eid, pos.now_iso(), "Payment type correction", f"{label}: {reason.strip()}", staff.actor()))
        pos.save_version(db, eid, staff.actor(), "payment_type_correction")
    return {"ok": True, **cash, "marked_paid": mark_paid and (not view["cod"] or amount==view["due_cents"]),
            "payment_recorded": mark_paid, "remaining_cents":view["due_cents"]-amount if mark_paid else view["due_cents"], "house_charged": method == payment_types.HOUSE,
            "buyer_name": view["buyer_name"], "account_key": view["account_key"],"wire_out_queued":wire_queued}


def install(pos):
    @pos.app.get("/api/order/{eid}/payment-type")
    async def order_payment_type_preview(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            _, _, view = snapshot(db, eid)
            relay=pos.wire_out.row_for(db,eid)
            view['wire_house_send_confirmation_required']=bool(relay and relay['state']!='sent')
            view['total_cents']=financials.cents(db.execute('SELECT grand_total FROM orders WHERE entity_id=?',(eid,)).fetchone()[0])
            try:
                pos.wire_out.validate_payment(pos, db, eid)
                view["wire_issue"] = None
            except ValueError as exc:
                view["wire_issue"] = str(exc)
            types = payment_types.choices(db)
            types["rows"] = [row for row in types["rows"] if row["code"] != payment_types.HOUSE or view["allow_house"]]
            processor, pending = processor_view(pos, db, eid, view, staff.CURRENT.get())
            view.update(card_processor=processor, card_pending=pending)
        return {**view, "types": types}

    @pos.app.post("/api/order/{eid}/payment-type")
    async def order_payment_type_correct(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(correct, pos, eid, await json_object(request))

    @pos.app.post("/api/order/{eid}/payment-type/card")
    async def order_payment_type_card(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        if request.url.scheme != "https" or request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return JSONResponse({"error": "Same-origin HTTPS required."}, 403)
        return await run_in_threadpool(charge_card, pos, eid, await json_object(request, 4096))
