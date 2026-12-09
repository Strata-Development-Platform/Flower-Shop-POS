"""Staff review of web requests and captured, unposted CardPointe payments."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from fastapi import Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import staff, gateway_reversals as reversals, inventory_reservations, order_refunds
    from .cardpointe import GatewayUncertain
    from .request_payloads import json_object
else:
    import staff, gateway_reversals as reversals, inventory_reservations, order_refunds
    from cardpointe import GatewayUncertain
    from request_payloads import json_object

SCHEMA = """CREATE TABLE IF NOT EXISTS web_order_decisions (
    source TEXT NOT NULL, request_key TEXT NOT NULL, status TEXT NOT NULL,
    reviewer TEXT NOT NULL, reason TEXT NOT NULL, decided_at TEXT NOT NULL,
    order_id INTEGER, location_id INTEGER, PRIMARY KEY(source,request_key))"""


def decision(db, source, key):
    return db.execute("SELECT * FROM web_order_decisions WHERE source=? AND request_key=?",
                      (source,key)).fetchone()


def public_state(db, attempt):
    record = decision(db, "card", attempt["checkout_key"])
    if record and record["status"] == "rejected":
        return "rejected"
    if record or reversals.get(db, attempt["id"]):
        return "refund_review"
    return "awaiting_acceptance"


def visible(user, location):
    return user.admin or (user.location is not None and user.allows("sell") and location in (None,user.location))


def inbox(pos, alerts):
    user = staff.CURRENT.get()
    rows = []
    with closing(pos.get_db()) as db:
        stores = dict(db.execute("SELECT id,name FROM locations").fetchall())
        def add(source,key,loc,state,created,details,amount=None,mode=None,kind=None):
            if not visible(user,loc):
                return
            if alerts and state not in ("pending","refund_review","payment_review"):
                return
            item = dict(source=source,key=key,status=state)
            if not alerts:
                record = decision(db,source,key)
                item.update(location=stores.get(loc,"Unassigned"),created=created,details=details,
                            cents=amount,sandbox=mode=="uat",reversal=kind,
                            decision=dict(record) if record else None)
            rows.append(item)
        for r in db.execute("""SELECT s.*,a.status AS payment_state,a.id AS attempt_id,
                a.created_at AS received,d.status AS decision_state,v.kind,v.status AS reversal_state
                FROM storefront_payment_sessions s JOIN gateway_payment_attempts a ON a.checkout_key=s.request_key
                LEFT JOIN web_order_decisions d ON d.source='card' AND d.request_key=s.request_key
                LEFT JOIN gateway_reversals v ON v.attempt_id=a.id
                WHERE a.provider='cardpointe' AND (a.status IN ('approved','review','uncertain','sending')
                    OR d.status='accepted') AND (?=0 OR (a.status!='posted' AND coalesce(d.status,'')!='rejected')) ORDER BY s.created DESC""",(int(alerts),)):
            state = r["decision_state"] or ("refund_review" if r["reversal_state"] else
                    "pending" if r["payment_state"]=="approved" else "payment_review")
            body = {} if alerts else json.loads(r["checkout"])
            details = {k:body.get(k) for k in ("sender_name","sender_phone","sender_email","recipient_name",
                       "recipient_phone","shipping_address","delivery_date","pickup_time","order_type",
                       "delivery_instructions","card_message","items","delivery_charge")}
            add("card",r["request_key"],r["location_id"],state,r["received"],details,
                r["amount_cents"],r["environment"],r["kind"])
        for r in db.execute("""SELECT s.*,d.status AS decision_state,d.location_id FROM storefront_requests s
                LEFT JOIN web_order_decisions d ON d.source='request' AND d.request_key=s.request_key
                WHERE s.status='new' OR (?=0 AND d.status IS NOT NULL) ORDER BY created_at DESC""",(int(alerts),)):
            info=json.loads(r["details"])
            add("request",r["request_key"],r["location_id"] or info.get("location_id"),
                r["decision_state"] or "pending",r["created_at"],info)
    return {"rows":rows,"can_refund":order_refunds.can_approve(user)}


def reject(pos, payments, key, reason, reviewer):
    # Caller holds the same process-wide credential lock as checkout and acceptance.
    with closing(pos.get_rw()) as db:
        row=db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?", (key,)).fetchone()
        attempt=payments.existing(db,row)
        if not attempt or attempt["status"]!="approved" or not attempt["retrieval_ref"]:
            raise ValueError("Verify the original payment before rejecting.")
        mode=row["environment"]
        if mode!=payments.environment(pos):
            raise ValueError("The original payment environment is required.")
        gateway=pos.cardpointe.CardPointe(**payments.sandbox_credentials(pos)) if mode=="uat" else pos.production_gateway()
        if gateway.merchant_id!=attempt["merchant"]:
            raise ValueError("The original payment merchant is required.")
        with db:
            db.execute("INSERT OR IGNORE INTO web_order_decisions VALUES('card',?,'refund_review',?,?,?,NULL,?)",
                       (key,reviewer,reason,pos.now_iso(),row["location_id"]))
            if decision(db,"card",key)["status"]!="refund_review":
                raise ValueError("Already reviewed.")
        reversal=reversals.get(db,attempt["id"])
        if not reversal:
            reversal=reversals.reverse_verified_original(db,gateway,attempt,reviewer)
        elif reversal["status"]!="verified":
            ref=reversals.verify(gateway,attempt,reversal)
            if ref:
                reversal=reversals.write_outcome(db,reversal,"verified",ref)
        if reversal["status"]!="verified" or reversal["amount_cents"]!=row["amount_cents"]:
            raise ValueError("Return not verified. Use Check return. No ticket was created.")
        with db:
            db.execute("BEGIN IMMEDIATE")
            if mode=="production":
                inventory_reservations.settle(db,"card:"+key,"release")
            db.execute("UPDATE web_order_decisions SET status='rejected',decided_at=? WHERE source='card' AND request_key=?",
                       (pos.now_iso(),key))
            pos.audit(db,"storefront_payment_sessions",key,"rejected",None,reversal["kind"],actor=reviewer)
        return {"status":"rejected","reversal":reversal["kind"]}


def check_payment(pos,payments,key):
    with closing(pos.get_rw()) as db:
        row=db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?",(key,)).fetchone()
        attempt=payments.existing(db,row)
        mode=row["environment"]
        if not attempt or mode!=payments.environment(pos):
            raise ValueError("Check the original payment environment.")
        gateway=pos.cardpointe.CardPointe(**payments.sandbox_credentials(pos)) if mode=="uat" else pos.production_gateway()
        if gateway.merchant_id!=attempt["merchant"]:
            raise ValueError("Check the original merchant.")
        if attempt["status"]=="sending":
            attempt=payments.gateway_attempts.recover_interrupted_sender(db,attempt["id"])
        if attempt["status"] in ("review","uncertain"):
            attempt=payments.cardpointe_execution.reconcile(db,gateway,attempt["id"],environment=mode)
        if attempt["status"]=="declined":
            payments.release_unstarted_stock(pos,key)
        return {"status":attempt["status"]}


async def review_card(pos,payments,request,key,action,reason):
    user=staff.CURRENT.get()
    reviewer=staff.actor()
    if action=="reject" and not order_refunds.can_approve(user):
        return payments.fail("Refund approval permission required.",403)
    with pos.cardpointe_settings.lock(pos.CARDPOINTE_CONFIG):
        with closing(pos.get_rw()) as db,db:
            row=db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?", (key,)).fetchone()
            if not row or not visible(user,row["location_id"]):
                return payments.fail("Web order unavailable.",404)
            record=decision(db,"card",key)
            if record and record["status"]!="refund_review":
                return {"status":record["status"],"order_id":record["order_id"]}
            attempt=payments.existing(db,row)
            if action=="check":
                return await run_in_threadpool(check_payment,pos,payments,key)
            if not attempt or attempt["status"]!="approved":
                return payments.fail("Payment needs verification before review.")
            if action=="accept":
                if record or reversals.get(db,attempt["id"]):
                    return payments.fail("A return has started. This order cannot be accepted.")
                if hashlib.sha256(row["checkout"].encode()).hexdigest()!=row["digest"]:
                    return payments.fail("Checkout evidence changed.")
                mode=row["environment"]
                if mode!=payments.environment(pos):
                    return payments.fail("The original payment environment is required.")
                merchant=(payments.sandbox_credentials(pos)["merchant_id"] if mode=="uat"
                          else pos.production_gateway().merchant_id)
                if merchant!=attempt["merchant"]:
                    return payments.fail("The original payment merchant is required.")
                seller=payments.operator(db,row["location_id"])
                if (seller.id,seller.register)!=(row["actor"],row["register_id"]):
                    return payments.fail("The original selling identity and register are required.")
        if action=="reject":
            return await run_in_threadpool(reject,pos,payments,key,reason,reviewer)
        marker=staff.CURRENT.set(seller)
        try:
            result=await pos.create_order_body(request,json.loads(row["checkout"]),
                approved_gateway_attempt=attempt["id"],gateway_environment=row["environment"],web_reviewer=reviewer)
        finally:
            staff.CURRENT.reset(marker)
        if isinstance(result,Response):
            return result
        return {"status":"accepted","order_id":result["entity_id"]}


def install(pos,payments):
    @pos.app.get("/api/web-orders")
    async def web_order_queue(request: Request, alerts: bool=False):
        if denied:=await pos.guard(request):
            return denied
        return payments.response(await run_in_threadpool(inbox,pos,alerts))

    @pos.app.post("/api/web-orders/{source}/{key}")
    async def web_order_review(request: Request,source:str,key:str):
        if denied:=await pos.guard(request):
            return denied
        if pos.DEMO_MODE or source not in ("card","request") or not re.fullmatch("[a-f0-9]{32}",key):
            return payments.fail("Web order unavailable.",404)
        body=await json_object(request,4096)
        action=body.get("action")
        reason=body.get("reason","")
        if action not in ("accept","reject","check") or (action=="check" and source!="card") or not isinstance(reason,str) or len(reason)>500 or (action=="reject" and not reason.strip()):
            return payments.fail("Choose an action and give a reason for rejection.",400)
        try:
            if source=="request":
                return await run_in_threadpool(payments.storefront_orders.review,pos,key,action,reason.strip())
            return await review_card(pos,payments,request,key,action,reason.strip())
        except ValueError as exc:
            return payments.fail(str(exc))
        except (LookupError,sqlite3.Error,OSError,GatewayUncertain):
            return payments.fail("Could not confirm the decision. Refresh Web Orders before continuing.")
