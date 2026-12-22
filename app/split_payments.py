"""Apply a single reviewed tender to a saved POS ticket under the checkout write lock."""

import json
import re
from decimal import Decimal

if __package__:
    from . import (
        card_display,
        cash_tender,
        clover_cloud,
        financials,
        gateway_checkout,
        order_pricing,
        order_refunds,
        order_removal,
        payment_types,
        staff,
    )
else:
    import card_display
    import cash_tender
    import clover_cloud
    import financials
    import gateway_checkout
    import order_pricing
    import order_refunds
    import order_removal
    import payment_types
    import staff

to_cents = financials.cents
METHODS = ("cash", "credit_card", "check", "house_account")


def ticket(db, eid, user):
    if type(eid) is not int or eid <= 0 or not user.location or not user.register or not user.allows("sell"):
        raise ValueError("Select a selling location and register.")
    row = db.execute(
        """SELECT o.* FROM orders o JOIN registers r ON r.location_id=o.selling_location_id
        WHERE o.entity_id=? AND o.selling_location_id=? AND r.id=? AND r.active AND o.source='clone'""",
        (eid, user.location, user.register),
    ).fetchone()
    if not row:
        raise ValueError("Choose a POS ticket at this selling location.")
    o = dict(row)
    if (
        o["payment_method"] not in ("split", "cash", "check", "credit_card", "cod", None)
        or o.get("is_draft")
        or financials.is_cancelled(o["status"], o["detail_status"])
        or (to_cents(o.get("total_refunded")) or 0) != 0
        or financials.is_house(o)
        or financials.is_wire_out(o)
        or o.get("fsn_number")
        or order_refunds.removed(db, eid)
        or order_removal.pending(db, eid)
        or db.execute(
            """SELECT 1 FROM payments p LEFT JOIN checkout_refunds r ON r.payment_id=p.id
                WHERE p.entity_id=? AND (p.source!='clone' OR r.id IS NOT NULL OR p.amount<=0)
                UNION ALL SELECT 1 FROM invoice_collections WHERE entity_id=?
                UNION ALL SELECT 1 FROM order_items WHERE entity_id=? AND voided
                UNION ALL SELECT 1 FROM web_order_decisions WHERE order_id=?""",
            (eid, eid, eid, eid),
        ).fetchone()
    ):
        raise ValueError("This order is unavailable for split payments. Review its payment history.")
    return o


def history(db, eid):
    cards = card_display.payment_labels(db, eid)
    rows = []
    for p in db.execute("SELECT * FROM payments WHERE entity_id=? ORDER BY id", (eid,)):
        label = payment_types.label(db, p["method"])
        if p["check_number"]:
            label += " #" + p["check_number"]
        if p["id"] in cards:
            label += " · " + cards[p["id"]]
        rows.append(
            dict(
                id=p["id"],
                label=label,
                cents=to_cents(p["amount"]),
                paid_at=p["paid_at"],
                change=p["cash_change_cents"],
                payer=p["note"] or "",
            )
        )
    return rows


def balance(db, order):
    eid = order["entity_id"]
    paid = to_cents(order["total_paid"]) or 0
    gross = to_cents(order["grand_total"]) or 0
    rows = history(db, eid)
    if any(not p["cents"] for p in rows) or sum(p["cents"] for p in rows) != paid or gross < paid:
        raise ValueError("Reconcile this ticket’s payment records before continuing.")
    return dict(
        entity_id=eid,
        increment_id=order["increment_id"],
        total=gross,
        paid=paid,
        due=gross - paid,
        payments=rows,
        house=bool(order["customer_id"] and paid and paid < gross),
        paper=bool(db.execute("SELECT 1 FROM quick_ticket_entries WHERE entity_id=?", (eid,)).fetchone()),
    )


def check_reservation(db, body):
    """Also run inside the processor reservation transaction, before contacting a device."""
    eid, key = body["split_order_id"], body["request_key"]
    row = db.execute(
        "SELECT grand_total,total_paid,house_account_due_date,status,detail_status,total_refunded FROM orders WHERE entity_id=?",
        (eid,),
    ).fetchone()
    if (
        not row
        or row[2]
        or row[5]
        or financials.is_cancelled(row[3], row[4])
        or to_cents(row[0]) != body.get("split_total")
        or (to_cents(row[1]) or 0) != body.get("split_paid")
        or order_removal.pending(db, eid)
        or order_refunds.removed(db, eid)
    ):
        raise ValueError("The balance changed. Reopen Split Payment.")
    if pending(db, eid, key):
        raise ValueError("An earlier card payment needs recovery. Check it before collecting more.")


def pending(db, eid, key=""):
    prefix = f"sp{eid}_*"
    return bool(
        db.execute(
            """SELECT 1 FROM gateway_payment_attempts WHERE checkout_key GLOB ? AND checkout_key!=?
            AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=gateway_payment_attempts.id)
            AND status NOT IN ('declined','posted')""",
            (prefix, key),
        ).fetchone()
        or clover_cloud.installed(db)
        and db.execute(
            """SELECT 1 FROM clover_sales WHERE checkout_key GLOB ?
                AND checkout_key!=? AND state IN ('pending','approved')""",
            (prefix, key),
        ).fetchone()
    )


def quote(pos, db, eid, body, *, order=None):
    user = staff.CURRENT.get()
    order = order or ticket(db, eid, user)
    if pos.order_payment_type.pending_card(db, eid):
        raise ValueError("Resolve the pending card payment before continuing.")
    state = balance(db, order)
    state["test_ticket"] = pos.payment_receipts.is_test_order(db, eid)
    if not body:
        if pending(db, eid):
            state["pending"] = True
            draft = db.execute(
                """SELECT g.checkout_key FROM gateway_payment_attempts g
                JOIN gateway_recovery_drafts d USING(checkout_key)
                WHERE g.checkout_key GLOB ? AND g.provider='cardpointe' AND g.environment='production'
                AND NOT EXISTS (SELECT 1 FROM gateway_checkout_resolutions x WHERE x.attempt_id=g.id)
                AND g.status NOT IN ('declined','posted') AND d.kind='order' AND g.actor=d.actor
                AND d.actor=? AND d.location_id=? AND d.register_id=?""",
                (f"sp{eid}_*", str(user.id), user.location, user.register),
            ).fetchone()
            if draft:
                state["recovery_key"] = draft[0]
        return state
    if pending(db, eid, body.get("request_key") if isinstance(body.get("request_key"), str) else ""):
        raise ValueError("Check the pending card payment on the original register before collecting more.")
    payment = body.get("payment")
    if (
        not isinstance(payment, dict)
        or set(payment) != {"amount", "method"}
        or payment["method"] not in METHODS
    ):
        raise ValueError("Choose Cash, Check, Credit or House Account.")
    method = payment["method"]
    amount = to_cents(order_pricing.amount(payment["amount"], "Payment amount"))
    if type(amount) is not int or not 0 < amount <= state["due"]:
        raise ValueError("Enter a positive amount up to the remaining balance.")
    if method == "house_account" and (not state["house"] or amount != state["due"]):
        raise ValueError("A registered customer and a partial payment are required to bill the remainder.")
    if method == "check" and not payment_types.check_number(body.get("check_number"), method):
        raise ValueError("Enter the check number.")
    payer = body.get("payer", "")
    if not isinstance(payer, str) or len(payer) > 100 or not payer.isprintable():
        raise ValueError("Enter a payer name on one line, up to 100 characters.")
    cash = cash_tender.quote(method, amount, body.get("cash_received"))
    settings = pos.read_settings(db, location=user.location, register=user.register)
    fee = tax = 0
    if method == "credit_card" and not state["paper"]:
        if body.get("waive_credit_card_fee", False) is not True:
            rate = order_pricing.configured_credit_fee_rate(settings)
            fee = to_cents(order_pricing.credit_card_fee(Decimal(amount) / 100, rate))
            if (
                fee
                and not order["tax_exempt_id"]
                and order_pricing.configured_credit_fee_tax(settings)
                and (order["subtotal"] or order["wire_out_fee"] or to_cents(order["tax"]))
            ):
                rate = order_pricing.rate(order["report_tax_rate"] or "0", "Sales tax")
                tax = to_cents(Decimal(fee) * rate / 10000)
    return dict(**state, applied=amount, fee=fee, fee_tax=tax, charge=amount + fee + tax, **cash)


def post(pos, db, body, *, preflight, gateway_id, environment, clover):
    eid, key = body["split_order_id"], body.get("request_key")
    user = staff.CURRENT.get()
    if (
        not isinstance(key, str)
        or type(eid) is not int
        or not re.fullmatch(f"sp{eid}_" + r"[A-Za-z0-9-]{16,50}", key)
        or body.get("items") != []
        or body.get("charge_to_house_account")
        or body.get("wire_out")
        or "order_draft_revision" in body
        or "storefront_delivery_policy" in body
    ):
        raise ValueError("Use the reviewed split payment reference.")
    order = ticket(db, eid, user)
    q = quote(pos, db, eid, body, order=order)
    check_reservation(db, body)
    if (
        body.get("split_fee") != q["fee"]
        or body.get("split_fee_tax") != q["fee_tax"]
        or to_cents(order_pricing.amount(body.get("expected_payment_total"), "Reviewed payment"))
        != q["charge"]
    ):
        raise ValueError("Payment total changed. Review the payment again.")
    method = body["payment"]["method"]
    if method == "credit_card" and not q["paper"] and not clover:
        if pos.read_settings(db, location=user.location).get("clover_register_mode") == "required":
            raise ValueError("Use the required Clover terminal.")
    if method == "credit_card" and not q["paper"]:
        sandbox = environment == "uat" or (preflight and not clover and pos.cardpointe_pos_sandbox_enabled())
        if sandbox != q["test_ticket"]:
            raise ValueError(
                "Sandbox cards require a dedicated test ticket. Live cards require a regular ticket."
            )
        if sandbox and not pos.cardpointe_test_accounts.is_test_account(db, order["customer_id"]):
            raise ValueError("Choose a dedicated sandbox test customer.")
    gateway = None
    if gateway_id or preflight or clover:
        if method != "credit_card" or q["paper"]:
            raise ValueError("Choose an eligible card payment.")
        digest = gateway_checkout.context_digest(
            body,
            staff_id=user.id,
            location_id=user.location,
            register_id=user.register,
            amount_cents=q["charge"],
        )
        proof = dict(checkout_key=key, context_hash=digest, amount_cents=q["charge"])
        if preflight:
            return dict(ok=True, charged=False, saved=False, **proof)
        if clover:
            if not clover_cloud.validate(db, proof, user):
                raise ValueError("Clover approval does not match this payment.")
        else:
            gateway = gateway_checkout.validate_approved(
                db, gateway_id, actor=str(user.id), environment=environment, **proof
            )
    elif method == "credit_card":
        if (
            body.get("external_card_confirmed") is not True
            or pos.cardpointe_pos_unresolved(db, str(user.id))
            or clover_cloud.pending(db, user)
        ):
            raise ValueError("Confirm the completed external payment and resolve any pending card payment.")
        if (
            not q["paper"]
            and pos.cardpointe_production_enabled()
            and not pos.cardpointe_pos_production_enabled()
        ):
            if not pos.cardpointe_activation_status()["allow_external"]:
                raise ValueError("External payment recording is disabled.")
    if method == "house_account":
        due_date = financials.net_30_due_date(order["order_date_disp"])
        db.execute("UPDATE orders SET house_account_due_date=? WHERE entity_id=?", (due_date, eid))
        pos.audit(db, "orders", eid, "house_account_due_date", None, due_date)
        payment_id = None
    else:
        number = payment_types.check_number(body.get("check_number"), method)
        payment_id = db.execute(
            """INSERT INTO payments(entity_id,method,amount,note,source,
            collection_location_id,register_id,check_number,paid_at) VALUES(?,?,?,?,'clone',?,?,?,?)""",
            (
                eid,
                method,
                q["charge"] / 100,
                body.get("payer", "").strip() or None,
                user.location,
                user.register,
                number,
                pos.now_iso(),
            ),
        ).lastrowid
        cash_tender.save(
            db, "payments", payment_id, cash_tender.quote(method, q["charge"], body.get("cash_received"))
        )
        if gateway:
            gateway_checkout.bind_payment(
                db,
                gateway_id,
                payment_id=payment_id,
                entity_id=eid,
                actor=str(user.id),
                location_id=user.location,
                register_id=user.register,
                environment=environment,
                **proof,
            )
        if clover:
            clover_cloud.link(db, key, eid, payment_id=payment_id)
        if body.get("waive_credit_card_fee") is True and method == "credit_card":
            pos.audit(db, "payments", payment_id, "credit_card_fee_waived", None, "1")
        total = (q["total"] + q["fee"] + q["fee_tax"]) / 100
        db.execute(
            """UPDATE orders SET grand_total=?,base_grand_total=?,total_paid=?,tax=?,
            cc_fee=?,payment_method='split',payment_method_print='Split Payment' WHERE entity_id=?""",
            (
                total,
                total,
                (q["paid"] + q["charge"]) / 100,
                ((to_cents(order["tax"]) or 0) + q["fee_tax"]) / 100,
                ((to_cents(order["cc_fee"]) or 0) + q["fee"]) / 100 or None,
                eid,
            ),
        )
        pos.audit(
            db,
            "orders",
            eid,
            "split_payment",
            None,
            json.dumps(
                dict(
                    payment_id=payment_id,
                    method=method,
                    applied=q["applied"],
                    fee=q["fee"],
                    fee_tax=q["fee_tax"],
                )
            ),
        )
    settled = q["applied"] == q["due"]
    if (
        settled
        and db.execute(
            """SELECT 1 FROM audit_log WHERE tbl='orders' AND row_id=?
            AND field='split_pickup' AND new='immediate'""",
            (str(eid),),
        ).fetchone()
    ):
        if (
            order["detail_status"]
            == (pos.read_settings(db, location=user.location).get("statuses") or pos.STATUSES_DEFAULT)
            .split("|")[0]
            .strip()
        ):
            db.execute("UPDATE orders SET detail_status='Taken/Delivered' WHERE entity_id=?", (eid,))
            pos.audit(db, "orders", eid, "detail_status", order["detail_status"], "Taken/Delivered")
    if settled and q["paper"]:
        db.execute(
            """UPDATE quick_ticket_entries SET payment_state=?,payment_day=date(?) WHERE entity_id=?""",
            ("house" if not payment_id else "paid", pos.now_iso(), eid),
        )
    if (
        settled
        and not q["paper"]
        and environment == "production"
        and not pos.payment_receipts.is_test_order(db, eid)
    ):
        rows = history(db, eid)
        pos.payment_receipts.queue(
            pos,
            db,
            event=f"order:{eid}:split",
            location=user.location,
            method="split",
            cents=sum(r["cents"] for r in rows),
            reference=f"Order #{order['increment_id']}",
            customer_id=order["customer_id"],
            email=order["customer_email"],
            tenders=rows,
        )
    pos.save_version(db, eid, staff.actor(), "split-payment")
    return dict(
        ok=True,
        entity_id=eid,
        increment_id=order["increment_id"],
        payment_id=payment_id,
        grand_total=(q["total"] + q["fee"] + q["fee_tax"]) / 100,
        remaining=q["due"] - q["applied"],
        billed=method == "house_account",
        change_cents=q.get("cash_change_cents", 0),
    )
