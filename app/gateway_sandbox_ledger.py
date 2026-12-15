"""Sandbox-only order orchestration; callers must hold the gateway lock.

No public endpoint calls this service while the sandbox ledger gate is closed.
"""
import re
import sqlite3
from contextlib import closing
from copy import deepcopy
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
if __package__:
    from . import gateway_attempts, cardpointe_execution
else:
    import gateway_attempts, cardpointe_execution


async def complete_order(pos, request, body, *, gateway, actor, token=None, expiry=None,
                         retail_checkout=False, retail_pickup=False, retail_taken=False, ecommerce=False,defer_post=False,billing=None,
                         pos_checkout=False,on_reserve=None):
    if not getattr(pos, 'cardpointe_sandbox_ledger_enabled', lambda: False)():
        return JSONResponse({'error': 'Sandbox order posting is disabled.'}, 403)
    if not re.fullmatch(r'https://[A-Za-z0-9-]+-uat\.cardconnect\.com/cardconnect/rest/', gateway.base, re.I):
        return JSONResponse({'error': 'A sandbox gateway is required.'}, 409)
    key = body.get('request_key') if isinstance(body, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', key):
        return JSONResponse({'error': 'A stable checkout reference is required.'}, 400)
    options = dict(retail_checkout=retail_checkout, retail_pickup=retail_pickup, retail_taken=retail_taken)
    try:
        def find():
            with closing(pos.get_db()) as db:
                rows = db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=?', (key,)).fetchall()
                if len(rows) > 1:
                    raise ValueError('Ambiguous checkout reference.')
                row = gateway_attempts.get(db, rows[0][0]) if rows else None
                if row and (row['provider'], row['environment'], row['merchant'], row['actor']) != (
                        'cardpointe', 'uat', gateway.merchant_id, actor):
                    raise ValueError('Payment environment mismatch.')
                return row
        row = await run_in_threadpool(find)
        if pos_checkout:
            if ecommerce:
                raise ValueError('POS checkout cannot use the website payment scope.')
            enabled=getattr(pos,'cardpointe_pos_sandbox_enabled',lambda:False)()
            if not enabled and token is not None:
                return JSONResponse({'error':'CardPointe sandbox is not enabled for new POS payments.'},403)
            if row or token is None:
                def allowed():
                    user=pos.staff.CURRENT.get()
                    with closing(pos.get_db()) as db:
                        return bool(row and user and getattr(pos,'cardpointe_pos_attempt_allowed',lambda *a,**kw:False)(
                            db,row['id'],checkout_key=key,environment='uat',actor=actor,
                            location=user.location,register=user.register,kind='register' if retail_checkout else 'order',
                            allow_pending=enabled and token is not None))
                if not await run_in_threadpool(allowed):
                    return JSONResponse({'error':'The original sandbox POS payment could not be verified for recovery.'},403)
            elif not enabled:
                return JSONResponse({'error':'CardPointe sandbox is not enabled for new POS payments.'},403)
        if not row or row['status'] != 'posted':
            preflight = await pos.create_order_body(request, deepcopy(body), gateway_preflight=True, **options)
            if isinstance(preflight, Response):
                return preflight
            if (not isinstance(preflight, dict) or preflight.get('ok') is not True
                    or preflight.get('charged') is not False or preflight.get('saved') is not False
                    or preflight.get('checkout_key') != key):
                raise ValueError('A verified unpaid checkout is required.')
            def authorize():
                with closing(pos.get_rw()) as db:
                    reserve_callback=on_reserve
                    if pos_checkout:
                        def reserve_callback(connection,stamp):
                            if on_reserve is not None:
                                on_reserve(connection,stamp)
                            pos.cardpointe_pos_record(connection,preflight,gateway,actor=actor,
                                kind='register' if retail_checkout else 'order',created_at=stamp,environment='uat')
                    attempt = gateway_attempts.reserve_uat(db, checkout_key=preflight['checkout_key'],
                        merchant=gateway.merchant_id, amount_cents=preflight['amount_cents'],
                        actor=actor, context_hash=preflight['context_hash'],on_reserve=reserve_callback)
                    if attempt['status'] == 'pending' and token is not None:
                        extra = {"billing": billing} if billing is not None else {}
                        return cardpointe_execution.execute(db, gateway, attempt['id'], token=token,
                            expiry=expiry, environment='uat', ecommerce=ecommerce, **extra)
                    return attempt
            row = await run_in_threadpool(authorize)
        if row['status'] not in ('approved', 'posted'):
            return JSONResponse({'error': 'Test payment requires review; do not resend.',
                'attempt_id': row['id'], 'payment_status': row['status'], 'order_saved': False}, 409)
        if defer_post:
            return {"payment_status":row["status"],"order_saved":False}
        result = await pos.create_order_body(request, deepcopy(body), approved_gateway_attempt=row['id'],
                                             gateway_environment='uat', **options)
        if isinstance(result, Response):
            return JSONResponse({'error': 'Test payment exists but order posting was not confirmed. Recover it before retrying.',
                'attempt_id': row['id'], 'order_saved': False}, 409)
        return result
    except (ValueError, LookupError, sqlite3.Error, OSError):
        return JSONResponse({'error': 'Test checkout outcome could not be confirmed. Resolve the original reference.'}, 409)


def complete_collection(pos, gateway, customer_id, body, user, *, preflight, post_collection, token=None, expiry=None):
    """Process a test-account collection; caller owns the configuration lock."""
    if not getattr(pos,'cardpointe_sandbox_ledger_enabled',lambda:False)() or not user.allows('collect'):
        return JSONResponse({'error':'Sandbox account payments are unavailable.'},403)
    if not re.fullmatch(r'https://[A-Za-z0-9-]+-uat\.cardconnect\.com/cardconnect/rest/',gateway.base,re.I):
        return JSONResponse({'error':'A sandbox gateway is required.'},409)
    key=body.get('request_key') if isinstance(body,dict) else None
    if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',key):
        return JSONResponse({'error':'A stable collection reference is required.'},400)
    try:
        with closing(pos.get_db()) as db:
            rows=db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=?',(key,)).fetchall()
            if len(rows)>1:
                raise ValueError('Ambiguous sandbox collection reference.')
            row=gateway_attempts.get(db,rows[0][0]) if rows else None
        if row and (row['provider'],row['environment'],row['merchant'],row['actor'])!=(
                'cardpointe','uat',gateway.merchant_id,str(user.id)):
            raise ValueError('Sandbox collection identity changed.')
        if not row or row['status']!='posted':
            checked=preflight(customer_id,deepcopy(body),user,sandbox_ledger=True)
            if isinstance(checked,Response):
                return checked
            if (not isinstance(checked,dict) or checked.get('ok') is not True or checked.get('charged') is not False
                    or checked.get('saved') is not False or checked.get('checkout_key')!=key):
                raise ValueError('An unpaid, validated test collection is required.')
            with closing(pos.get_rw()) as db:
                row=gateway_attempts.reserve_uat(db,checkout_key=key,merchant=gateway.merchant_id,
                    amount_cents=checked['amount_cents'],actor=str(user.id),context_hash=checked['context_hash'])
                if row['status']=='pending' and token is not None:
                    row=cardpointe_execution.execute(db,gateway,row['id'],token=token,expiry=expiry,environment='uat')
        if row['status'] not in ('approved','posted'):
            return JSONResponse({'error':'Test payment requires review; do not resend.',
                'attempt_id':row['id'],'payment_status':row['status']},409)
        result=post_collection(customer_id,deepcopy(body),user,approved_gateway_attempt=row['id'],gateway_environment='uat')
        if isinstance(result,Response):
            return JSONResponse({'error':'Test payment exists but account posting was not confirmed. Recover the original reference.',
                'attempt_id':row['id']},409)
        return result
    except (ValueError,LookupError,sqlite3.Error,OSError):
        return JSONResponse({'error':'Test account payment outcome could not be confirmed. Resolve the original reference.'},409)
