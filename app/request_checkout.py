"""CardPointe online payment requests, with one durable reservation per reviewed payment."""

import base64
import json
import re
import sqlite3
from contextlib import closing
from decimal import Decimal
from hashlib import sha256

from fastapi.responses import Response

if __package__:
    from . import (
        cardpointe_execution,
        financials,
        gateway_attempts,
        gateway_checkout,
        order_pricing,
        print_documents,
        shop_branding,
        staff,
        statement_email,
    )
    from . import payment_requests as links
else:
    import cardpointe_execution
    import financials
    import gateway_attempts
    import gateway_checkout
    import order_pricing
    import payment_requests as links
    import print_documents
    import shop_branding
    import staff
    import statement_email


def operator(db, location):
    if not db.execute("SELECT 1 FROM locations WHERE id=? AND active", (location,)).fetchone():
        raise ValueError("Shop location unavailable.")
    db.execute("""INSERT OR IGNORE INTO staff_accounts(username,name,password_hash,active,must_change_password)
        VALUES('__payment_requests__','Online payments','!payment-requests',0,0)""")
    actor = db.execute("""SELECT id FROM staff_accounts WHERE username='__payment_requests__'
        AND active=0 AND company_role IS NULL AND password_hash IN ('!payment-requests','disabled')""").fetchone()
    db.execute("INSERT OR IGNORE INTO registers(location_id,name) VALUES(?,'Payment links')", (location,))
    reg = db.execute(
        "SELECT id FROM registers WHERE location_id=? AND name='Payment links' AND active", (location,)
    ).fetchone()
    if not actor or not reg:
        raise ValueError("Online payment register unavailable.")
    return staff.Staff(actor[0], "__payment_requests__", "Online payments", None, location, reg[0], False, {})


def cid(r):
    key = r["target"].removeprefix("customer:")
    return int(key) if key.isdecimal() else key


def allocate(invoices, amount, selected):
    if selected is not None and (
        not isinstance(selected, list)
        or any(type(n) is not int for n in selected)
        or not selected
        or len(set(selected)) != len(selected)
        or not set(selected) <= {i["entity_id"] for i in invoices}
    ):
        raise ValueError("Choose current invoices.")
    result = []
    for i in invoices:
        if selected is not None and i["entity_id"] not in selected:
            continue
        value = min(i["cents"], amount)
        if value:
            result.append(dict(entity_id=i["entity_id"], cents=value))
        amount -= value
    if amount:
        raise ValueError("Choose an amount within the selected invoices.")
    return result


def quote(pos, db, r, who, body):
    opts = json.loads(r["options"])
    due, invoices, applies = links.available(pos, db, r)
    amount = body.get("amount")
    if type(amount) is not int or not 0 < amount <= due or (amount != due and not opts["partial"]):
        raise ValueError("Review the remaining amount and try again.")
    if opts["accept"] and amount != r["cap"]:
        raise ValueError("Review the revised deposit with the shop.")
    if db.execute(
        "SELECT 1 FROM payment_requests WHERE target=? AND pending IS NOT NULL AND id<>?",
        (r["target"], r["id"]),
    ).fetchone():
        raise ValueError("An earlier payment is being verified.")
    if invoices:
        allocations = allocate(invoices, amount, body.get("selected"))
        q = pos.request_account_quote(
            db,
            cid(r),
            "credit_card",
            amount,
            who.location,
            who.register,
            invoice_allocations=allocations,
            waive=opts["waive"],
            online=True,
        )
        if not isinstance(q, dict) or q["store_credit_cents"] or q["applied_cents"] != amount:
            raise ValueError("Invoice balances or taxes need shop review.")
        for item in allocations:
            pos.wire_out.validate_payment(pos, db, item["entity_id"])
    else:
        if body.get("selected") is not None:
            raise ValueError("Unexpected invoice selection.")
        p = db.execute(
            "SELECT * FROM proposals WHERE entity_id=?", (int(r["target"].split(":")[1]),)
        ).fetchone()
        shop = pos.read_settings(db, location=who.location, register=who.register)
        fee = (
            0
            if opts["waive"]
            else financials.cents(
                order_pricing.credit_card_fee(
                    Decimal(amount) / 100, order_pricing.configured_credit_fee_rate(shop)
                )
            )
        )
        tax = 0
        if fee and order_pricing.configured_credit_fee_tax(shop) and p["tax_amount"]:
            rate = order_pricing.rate(p["tax_percentage"], "Proposal tax rate")
            tax = financials.cents(Decimal(fee) * rate / 10000)
        q = dict(
            cents=amount,
            fee_cents=fee,
            fee_tax_cents=tax,
            total_cents=amount + fee + tax,
            applies=applies,
            allocations=[],
            quote_hash=links.digest([r["target"], r["revision"], r["kind"], applies, due, amount, fee, tax]),
        )
    q["review"] = links.digest(
        [r["id"], r["paid"], r["expires"], who.id, who.location, who.register, q["quote_hash"], due]
    )
    return q


def context_hash(r, key, who, q):
    if q["allocations"]:
        return gateway_checkout.collection_digest(cid(r), key, who, q["quote_hash"])
    return links.digest([key, q["review"], who.id, r["id"]])


def post_account(pos, db, r, key, who, q, attempt):
    db.execute(
        "INSERT INTO account_collection_requests VALUES(?,?,?,?,?,?,?,?,'{}')",
        (key, cid(r), who.location, who.id, who.register, "credit_card", q["cents"], q["quote_hash"]),
    )
    ids = [
        pos.request_invoice_post(
            db,
            a["entity_id"],
            a["cents"],
            "credit_card",
            who,
            "account:" + sha256(f"{key}:{a['entity_id']}".encode()).hexdigest(),
            account_request_key=key,
            fee=a["fee_cents"],
            fee_tax=a["fee_tax_cents"],
        )
        for a in q["allocations"]
    ]
    db.execute("INSERT INTO collection_receipts(collection_id,status) VALUES(?,'pending')", (ids[0],))
    response = {k: v for k, v in q.items() if k not in ("quote_hash", "review")}
    response.update(ok=True, collection_id=ids[0])
    db.execute(
        "UPDATE account_collection_requests SET response=? WHERE request_key=?", (json.dumps(response), key)
    )
    gateway_checkout.bind_collection(db, attempt["id"], key=key, user=who, customer_id=cid(r), quote=q)
    return "account:" + key


def post_proposal(pos, db, r, key, q, attempt, saved):
    pid = int(r["target"].split(":")[1])
    stamp = pos.now_iso()
    note = "Online payment · " + key
    if saved["signer"]:
        note += " · Proposal accepted by " + saved["signer"]
    payment = db.execute(
        """INSERT INTO proposal_payments(proposal_id,amount,method,paid_on,notes,source,
        created_at,kind,applied_to_total,request_id) VALUES(?,?,'credit_card',?,?,'clone',?,?,?,?)""",
        (
            pid,
            q["cents"] / 100,
            links.today(pos, db, r["location"]).isoformat(),
            note,
            stamp,
            r["kind"],
            q["applies"],
            key,
        ),
    ).lastrowid
    if q["applies"]:
        db.execute(
            "UPDATE proposals SET total_paid_amount=round(coalesce(total_paid_amount,0)+?,2) WHERE entity_id=?",
            (q["cents"] / 100, pid),
        )
    if saved["signer"]:
        db.execute(
            "UPDATE proposals SET status=100 WHERE entity_id=? AND coalesce(status,0) NOT IN (110,200)",
            (pid,),
        )
        pos.audit(
            db,
            "proposals",
            pid,
            "online_acceptance",
            None,
            json.dumps(
                dict(
                    request=r["id"],
                    revision=r["revision"],
                    document=links.digest(r["document"]),
                    signer=saved["signer"],
                    email=r["recipient"],
                    agreed_at=saved["agreed_at"],
                    payment=payment,
                )
            ),
        )
    ref = "proposal_payments:" + str(payment)
    gateway_attempts.post_in_transaction(db, attempt["id"], ledger_writer=lambda con, row: ref)
    pos.audit(db, "proposal_payments", payment, "online_payment", None, key)
    return ref


def send_receipt(pos, db, r, who, q, key, stamp):
    shop = pos.read_settings(db, branding=True, location=r["location"])
    relay, _ = statement_email.configuration(pos, shop)
    contact = dict(account_key=r["target"], email=r["recipient"])
    message, _ = statement_email.customer_message(shop, relay, contact, "payment receipt")
    rows = [] if json.loads(r["options"])["private"] else q["allocations"]
    source = pos.payment_receipts.document(
        shop,
        links.request_name(r),
        stamp,
        "Credit",
        q["total_cents"],
        rows,
        0,
        q["fee_cents"],
        q["fee_tax_cents"],
        [] if rows else [dict(label="Payment applied", cents=q["cents"])],
    )
    print_documents.set_email_document(
        message, print_documents.printable_html(db, source), "payment-receipt.pdf"
    )
    statement_email.enqueue_request(
        pos, db, "payment-receipt:" + key, who.id, links.digest([key, stamp]), relay, [(contact, message)]
    )


def finalize(pos, db, key, attempt):
    with db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT * FROM request_payments WHERE checkout_key=?", (key,)).fetchone()
        r = links.find(db, saved["request_id"])
        if saved["posted"]:
            return receipt(saved)
        if r["pending"] != key or attempt["checkout_key"] != key:
            raise ValueError("Review payment history.")
        if attempt["status"] == "declined":
            db.execute("UPDATE payment_requests SET pending=NULL WHERE id=?", (r["id"],))
            return dict(status="declined")
        if attempt["status"] != "approved":
            return dict(status="pending")
        who = operator(db, r["location"])
        details = json.loads(saved["details"])
        q = quote(pos, db, r, who, details)
        if q["review"] != details["review"]:
            raise ValueError("Balance changed during payment. Review the original authorization.")
        gateway_checkout.validate_approved(
            db,
            attempt["id"],
            checkout_key=key,
            actor=str(who.id),
            context_hash=context_hash(r, key, who, q),
            amount_cents=q["total_cents"],
            environment="production",
        )
        marker = staff.CURRENT.set(who)
        try:
            if q["allocations"]:
                ledger = post_account(pos, db, r, key, who, q, attempt)
            else:
                ledger = post_proposal(pos, db, r, key, q, attempt, saved)
            stamp = pos.now_iso()
            db.execute(
                "UPDATE request_payments SET posted=?,ledger_key=? WHERE checkout_key=?", (stamp, ledger, key)
            )
            remaining = links.available(pos, db, {**r, "paid": r["paid"] + q["cents"]})[0]
            db.execute(
                """UPDATE payment_requests SET paid=paid+?,pending=NULL,state=?,issue=NULL WHERE id=?""",
                (q["cents"], "active" if remaining else "paid", r["id"]),
            )
            pos.audit(db, "payment_requests", r["id"], "posted", None, ledger)
            db.execute("SAVEPOINT receipt")
            try:
                send_receipt(pos, db, r, who, q, key, stamp)
            except (ValueError, OSError, sqlite3.Error):
                db.execute("ROLLBACK TO receipt")
                db.execute(
                    "UPDATE payment_requests SET issue='Payment posted. Review receipt delivery.' WHERE id=?",
                    (r["id"],),
                )
            db.execute("RELEASE receipt")
        finally:
            staff.CURRENT.reset(marker)
        return receipt(db.execute("SELECT * FROM request_payments WHERE checkout_key=?", (key,)).fetchone())


def receipt(row):
    return dict(
        status="paid",
        amount=row["amount"],
        fee=row["fee"],
        tax=row["tax"],
        posted=row["posted"],
        total=row["amount"] + row["fee"] + row["tax"],
        reference=row["checkout_key"][-10:],
    )


def verify(pos, user, ident):
    if not isinstance(ident, str) or not user.admin:
        raise ValueError("Administrator required.")
    with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG), closing(pos.get_rw()) as db:
        r = links.find(db, ident)
        key = r["pending"]
        row = db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=?", (key,)).fetchone()
        if not row or r["state"] != "active":
            raise ValueError("No pending payment.")
        gateway = pos.production_gateway()
        attempt = gateway_attempts.recover_interrupted_sender(db, row[0])
        if attempt["merchant"] != gateway.merchant_id:
            raise ValueError("Original processor required.")
        if attempt["status"] == "pending":
            # The exclusive processor lock proves no active sender can be between reservation and claim.
            with db:
                db.execute(
                    "UPDATE gateway_payment_attempts SET status='declined' WHERE id=? AND status='pending'",
                    (attempt["id"],),
                )
            attempt = gateway_attempts.get(db, row[0])
        if attempt["status"] in ("review", "uncertain"):
            attempt = cardpointe_execution.reconcile(db, gateway, row[0], environment="production")
        return finalize(pos, db, key, attempt)


def submit(pos, origin, body):
    key = body.get("key")
    if not isinstance(key, str) or not re.fullmatch(r"link_[a-f0-9]{32}", key):
        raise ValueError("Invalid reference.")
    with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG), closing(pos.get_rw()) as db:
        r, ident = links.checked(pos, db, body.get("secret"), origin)
        saved = db.execute("SELECT * FROM request_payments WHERE checkout_key=?", (key,)).fetchone()
        if saved:
            if saved["request_id"] != r["id"]:
                raise ValueError("Invalid reference.")
            if saved["posted"]:
                return receipt(saved)
            return dict(status="pending" if r["pending"] else "declined")
        if r["pending"] or r["state"] != "active":
            raise ValueError("Check the previous payment.")
        billing = pos.cardpointe.validate_billing(body.get("billing"))
        token, expiry = body.get("token"), body.get("expiry")
        if (
            not isinstance(token, str)
            or not re.fullmatch(r"9[0-9]{15}", token)
            or not isinstance(expiry, str)
            or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}", expiry)
        ):
            raise ValueError("Enter card information in the secure form.")
        signer = None
        if json.loads(r["options"])["accept"]:
            signer = body.get("signer")
            if (
                body.get("agree") is not True
                or not isinstance(signer, str)
                or not 2 <= len(signer.strip()) <= 120
                or not signer.isprintable()
            ):
                raise ValueError("Accept the proposal and enter your full name.")
            signer = signer.strip()
        gateway = pos.production_gateway()
        if gateway.merchant_id != ident["merchant_id"]:
            raise ValueError("Payment processor unavailable.")
        with db:
            who = operator(db, r["location"])
        q = quote(pos, db, r, who, body)
        if q["review"] != body.get("review"):
            raise ValueError("Review the latest balance.")

        def reserve(con, stamp):
            current, _ = links.checked(pos, con, body["secret"], origin)
            if (
                current["pending"]
                or current["state"] != "active"
                or quote(pos, con, current, who, body)["review"] != q["review"]
            ):
                raise ValueError("Review the latest balance.")
            if (
                con.execute(
                    "SELECT count(*) FROM request_payments WHERE request_id=? AND julianday(agreed_at)>julianday('now','-1 minute')",
                    (r["id"],),
                ).fetchone()[0]
                >= 6
            ):
                raise ValueError("Wait a minute before attempting payment again.")
            if (
                con.execute(
                    "SELECT count(*) FROM request_payments WHERE request_id=? AND agreed_at>=?",
                    (r["id"], stamp[:10]),
                ).fetchone()[0]
                >= 30
            ):
                raise ValueError("Contact the shop for payment help.")
            details = dict(amount=q["cents"], selected=body.get("selected"), review=q["review"])
            con.execute(
                """INSERT INTO request_payments(checkout_key,request_id,amount,fee,tax,details,signer,agreed_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (
                    key,
                    r["id"],
                    q["cents"],
                    q["fee_cents"],
                    q["fee_tax_cents"],
                    json.dumps(details),
                    signer,
                    stamp,
                ),
            )
            con.execute("UPDATE payment_requests SET pending=? WHERE id=?", (key, r["id"]))

        attempt = gateway_attempts.reserve_production(
            db,
            checkout_key=key,
            merchant=ident["merchant_id"],
            actor=str(who.id),
            amount_cents=q["total_cents"],
            context_hash=context_hash(r, key, who, q),
            on_reserve=reserve,
        )
        if not db.execute(
            "SELECT 1 FROM request_payments WHERE checkout_key=? AND request_id=?", (key, r["id"])
        ).fetchone():
            raise ValueError("Invalid payment reference.")
        result = cardpointe_execution.execute(
            db,
            gateway,
            attempt["id"],
            token=token,
            expiry=expiry,
            environment="production",
            ecommerce=True,
            billing=billing,
        )
        return finalize(pos, db, key, result)


def public(pos, origin, body):
    action = body.get("action")
    if action == "pay":
        return submit(pos, origin, body)
    with closing(pos.get_rw()) as db, db:
        r, ident = links.checked(pos, db, body.get("secret"), origin)
        opts = json.loads(r["options"])
        if action == "document" and not opts["private"] and r["document"]:
            return Response(
                print_documents.pdf_bytes(r["document"]),
                media_type="application/pdf",
                headers={"Content-Disposition": "attachment; filename=florist-document.pdf"},
            )
        if action == "quote":
            if r["pending"] or r["state"] != "active":
                raise ValueError("Check your payment history.")
            who = operator(db, r["location"])
            q = quote(pos, db, r, who, body)
            return dict(
                review=q["review"],
                amount=q["cents"],
                fee=q["fee_cents"],
                tax=q["fee_tax_cents"],
                total=q["total_cents"],
            )
        if action != "open":
            raise ValueError("Choose a payment.")
        shop = pos.read_settings(db, branding=True, location=r["location"])
        logo = shop_branding.read_logo(db)
        result = dict(
            shop=shop.get("shop_name") or "Your florist",
            phone=shop.get("shop_phone"),
            label=links.request_name(r),
            expires=r["expires"],
            document=bool(r["document"]) and not opts["private"],
            pending=bool(r["pending"]),
            accept=opts["accept"],
            partial=opts["partial"],
            site=ident["site"],
            due=0,
            invoices=[],
            logo=("data:" + logo[0] + ";base64," + base64.b64encode(logo[1]).decode()) if logo else None,
        )
        if r["state"] == "active" and not r["pending"]:
            due, rows, _ = links.available(pos, db, r)
            result.update(due=due, invoices=[] if opts["private"] or not opts["partial"] else rows)
        result["receipts"] = [
            receipt(row)
            for row in db.execute(
                "SELECT * FROM request_payments WHERE request_id=? AND posted IS NOT NULL ORDER BY posted",
                (r["id"],),
            )
        ]
        if not r["viewed"]:
            db.execute("UPDATE payment_requests SET viewed=? WHERE id=?", (pos.now_iso(), r["id"]))
        return result
