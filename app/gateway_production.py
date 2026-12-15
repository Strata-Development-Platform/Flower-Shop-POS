"""Production checkout service behind the explicit qualification gate.

Only an approved integration may supply authoritative preflight results. No raw
card data, customer contact details, or tokens are persisted here.
"""
import json
import re
import sqlite3
from contextlib import closing
from copy import deepcopy
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
if __package__:
    from . import gateway_attempts, cardpointe_execution
    from .cardpointe import validate_billing
else:
    import gateway_attempts
    import cardpointe_execution
    from cardpointe import validate_billing

def reserve_and_authorize(db,gateway,preflight,*,actor,token=None,expiry=None,terminal=None,hsn=None,staff_guard=True,on_reserve=None,ecommerce=False,billing=None):
    if (not isinstance(preflight,dict) or preflight.get("ok") is not True
            or preflight.get("charged") is not False or preflight.get("saved") is not False):
        raise ValueError("An authoritative unpaid checkout preflight is required.")
    if type(ecommerce) is not bool:
        raise ValueError("Invalid payment origin.")
    if billing is not None and not ecommerce:
        raise ValueError("Website billing requires a website payment.")
    if ecommerce and token is not None:
        billing = validate_billing(billing)
    session_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='storefront_payment_sessions'").fetchone()
    is_storefront = bool(session_table and db.execute("SELECT 1 FROM storefront_payment_sessions WHERE request_key=?",
                                                     (preflight.get("checkout_key"),)).fetchone())
    if ecommerce != is_storefront or (ecommerce and terminal is not None):
        raise ValueError("Payment origin does not match the checkout session.")
    if terminal is not None and (token is not None or expiry is not None or terminal.environment!="production"
            or terminal.merchant_id!=gateway.merchant_id or not hsn):
        raise ValueError("Production terminal and gateway identity must match.")
    if token is not None and (not isinstance(token,str) or not re.fullmatch(r"9[0-9]{15}",token)
            or not isinstance(expiry,str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}",expiry)):
        raise ValueError("Expected a valid hosted card token and expiration.")
    if not re.fullmatch(r"https://[A-Za-z0-9-]+\.cardconnect\.com/cardconnect/rest/",gateway.base):
        raise ValueError("Invalid production gateway endpoint.")
    if gateway.base.split(".cardconnect.com/",1)[0].lower().endswith("-uat"):
        raise ValueError("UAT credentials cannot authorize production checkout.")
    row=gateway_attempts.reserve_production(db,checkout_key=preflight["checkout_key"],
        merchant=gateway.merchant_id,amount_cents=preflight["amount_cents"],
        actor=actor,context_hash=preflight["context_hash"],staff_guard=staff_guard,on_reserve=on_reserve)
    if row["status"]=="pending" and terminal is not None:
        return cardpointe_execution.execute_terminal(db,gateway,terminal,hsn,row["id"],environment="production")
    if row["status"]=="pending" and token is not None:
        extra = {"ecommerce": True, "billing": billing} if ecommerce else {}
        return cardpointe_execution.execute(db,gateway,row["id"],token=token,
            expiry=expiry,environment="production",**extra)
    return row

async def complete_order(pos,request,body,*,gateway,actor,token=None,expiry=None,
                         retail_checkout=False,retail_pickup=False,retail_taken=False,terminal=None,hsn=None,staff_guard=True,on_reserve=None,ecommerce=False,defer_post=False,billing=None,pos_checkout=False):
    """Internal orchestration only. The caller must hold the credential lock.

    Authenticated routes must explicitly allow production processing before
    invoking this service.
    """
    staff_enabled = getattr(pos,"cardpointe_production_enabled",lambda:False)()
    website_scope = not staff_enabled and ecommerce is True and terminal is None
    optional_pos_scope = not staff_enabled and pos_checkout is True and ecommerce is False and terminal is None
    if not staff_enabled and not website_scope and not optional_pos_scope:
        return JSONResponse({"error":"Production payments are disabled."},403)
    if not isinstance(body,dict) or not isinstance(body.get("payment"),dict):
        return JSONResponse({"error":"Send a valid card checkout."},400)
    if body["payment"].get("method")!="credit_card" or body["payment"].get("raw") not in (None,""):
        return JSONResponse({"error":"Only hosted card payment data is supported."},400)
    key=body.get("request_key")
    if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}",key):
        return JSONResponse({"error":"A stable checkout reference is required."},400)
    options=dict(retail_checkout=retail_checkout,retail_pickup=retail_pickup,retail_taken=retail_taken)
    def existing():
        with closing(pos.get_db()) as db:
            rows=db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=?",(key,)).fetchall()
            if len(rows)>1:
                raise ValueError("Ambiguous payment reference.")
            if not rows:
                return None
            row=gateway_attempts.get(db,rows[0][0])
            if (row["provider"],row["environment"],row["merchant"],row["actor"])!=(
                    "cardpointe","production",gateway.merchant_id,actor):
                raise ValueError("Checkout belongs to another payment context.")
            return row
    try:
        row=await run_in_threadpool(existing)
        if optional_pos_scope:
            enabled = getattr(pos,'cardpointe_pos_production_enabled',lambda:False)()
            if not enabled and token is not None:
                return JSONResponse({'error':'CardPointe is not enabled for new POS payments.'},403)
            # No saved unsent attempt can become a new charge through recovery.
            # Historical servicing is restricted to this exact authenticated
            # order/register identity, including after disabling the option.
            if row or token is None:
                def pos_allowed():
                    user=pos.staff.CURRENT.get()
                    with closing(pos.get_db()) as db:
                        return bool(row and user and getattr(pos,'cardpointe_pos_attempt_allowed',lambda *a,**kw:False)(
                            db,row['id'],checkout_key=key,actor=actor,location=user.location,register=user.register,
                            kind='register' if retail_checkout else 'order',
                            allow_pending=enabled and token is not None))
                if not await run_in_threadpool(pos_allowed):
                    return JSONResponse({'error':'The original POS payment could not be verified for recovery.'},403)
            elif not enabled:
                return JSONResponse({'error':'CardPointe is not enabled for new POS payments.'},403)
        if website_scope:
            def website_allowed():
                with closing(pos.get_db()) as db:
                    session = db.execute("SELECT checkout FROM storefront_payment_sessions WHERE request_key=?", (key,)).fetchone()
                    if not session or json.loads(session["checkout"]) != body:
                        return False
                    if row:
                        return token is None and getattr(pos,"cardpointe_storefront_attempt_allowed",lambda *a,**kw:False)(
                            db,row["id"],checkout_key=key)
                    return getattr(pos,"cardpointe_storefront_checkout_allowed",lambda *a,**kw:False)(db,key,actor=actor)
            if not await run_in_threadpool(website_allowed):
                return JSONResponse({"error":"This website payment is not enabled or its saved checkout changed."},403)
        if ecommerce and token is not None and billing != body.get("gateway_billing"):
            raise ValueError("Website billing must match the saved checkout.")
        if not row or row["status"]!="posted":
            preflight=await pos.create_order_body(request,deepcopy(body),gateway_preflight=True,**options)
            if isinstance(preflight,Response):
                return preflight
            def authorize():
                with closing(pos.get_rw()) as db:
                    if website_scope and not row and not pos.cardpointe_storefront_checkout_allowed(
                            db,key,actor=actor,amount_cents=preflight["amount_cents"]):
                        raise ValueError("Website payment settings or quote changed.")
                    reserve_callback=on_reserve
                    if optional_pos_scope:
                        def reserve_callback(connection,stamp):
                            if on_reserve is not None:
                                on_reserve(connection,stamp)
                            pos.cardpointe_pos_record(connection,preflight,gateway,actor=actor,
                                kind='register' if retail_checkout else 'order',created_at=stamp)
                    return reserve_and_authorize(db,gateway,preflight,actor=actor,token=token,expiry=expiry,terminal=terminal,hsn=hsn,staff_guard=staff_guard,on_reserve=reserve_callback,ecommerce=ecommerce,billing=billing)
            row=await run_in_threadpool(authorize)
        if row["status"] not in ("approved","posted"):
            return JSONResponse({"error":"Payment is not verified for order posting.",
                "attempt_id":row["id"],"payment_status":row["status"],"order_saved":False},
                409,headers={"Cache-Control":"no-store"})
        if defer_post:
            return {"payment_status":row["status"],"order_saved":False}
        result=await pos.create_order_body(request,deepcopy(body),approved_gateway_attempt=row["id"],**options)
        if isinstance(result,Response):
            return JSONResponse({"error":"Payment exists but order posting could not be verified. Recover the existing checkout; do not charge again.",
                "attempt_id":row["id"],"payment_status":row["status"],"order_saved":False},
                409,headers={"Cache-Control":"no-store"})
        return result
    except gateway_attempts.StaffPaymentUnresolved as exc:
        return JSONResponse({"error":"An earlier card payment needs review. No new payment was sent.",
            "code":"prior_payment_unresolved","request_key":key,"prior_reference":exc.reference},
            409,headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,sqlite3.Error,OSError):
        return JSONResponse({"error":"Checkout outcome could not be confirmed. Resolve the original reference before collecting another payment."},
            409,headers={"Cache-Control":"no-store"})


def complete_collection(pos,gateway,customer_id,body,user,*,preflight,post_collection,token=None,expiry=None,terminal=None,hsn=None,on_reserve=None):
    """Internal account payment orchestration, caller owns the credentials lock."""
    if not getattr(pos,"cardpointe_production_enabled",lambda:False)():
        return JSONResponse({"error":"Production payments are disabled."},403)
    if not isinstance(body,dict) or body.get("method")!="credit_card":
        return JSONResponse({"error":"Choose credit card."},400)
    if not user.allows("collect"):
        return JSONResponse({"error":"Collection permission required."},403)
    key=body.get("request_key")
    if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}",key):
        return JSONResponse({"error":"A stable collection reference is required."},400)
    try:
        with closing(pos.get_db()) as db:
            rows=db.execute("SELECT id FROM gateway_payment_attempts WHERE checkout_key=?",(key,)).fetchall()
            if len(rows)>1:
                raise ValueError("Ambiguous payment reference.")
            row=gateway_attempts.get(db,rows[0][0]) if rows else None
        if row and (row["provider"],row["environment"],row["merchant"],row["actor"])!=(
                "cardpointe","production",gateway.merchant_id,str(user.id)):
            raise ValueError("Collection belongs to another payment context.")
        if not row or row["status"]!="posted":
            checked=preflight(customer_id,deepcopy(body),user)
            if isinstance(checked,Response):
                return checked
            with closing(pos.get_rw()) as db:
                row=reserve_and_authorize(db,gateway,checked,actor=str(user.id),token=token,expiry=expiry,terminal=terminal,hsn=hsn,on_reserve=on_reserve)
        if row["status"] not in ("approved","posted"):
            return JSONResponse({"error":"Payment is not verified for collection posting.",
                "attempt_id":row["id"],"payment_status":row["status"],"collection_saved":False},
                409,headers={"Cache-Control":"no-store"})
        result=post_collection(customer_id,deepcopy(body),user,approved_gateway_attempt=row["id"])
        if isinstance(result,Response):
            return JSONResponse({"error":"Payment exists but collection posting could not be verified. Recover the original reference; do not charge again.",
                "attempt_id":row["id"],"payment_status":row["status"],"collection_saved":False},
                409,headers={"Cache-Control":"no-store"})
        return result
    except gateway_attempts.StaffPaymentUnresolved as exc:
        return JSONResponse({"error":"An earlier card payment needs review. No new payment was sent.",
            "code":"prior_payment_unresolved","request_key":key,"prior_reference":exc.reference},
            409,headers={"Cache-Control":"no-store"})
    except (ValueError,LookupError,sqlite3.Error,OSError):
        return JSONResponse({"error":"Collection outcome could not be confirmed. Resolve the original reference before retrying."},
            409,headers={"Cache-Control":"no-store"})
