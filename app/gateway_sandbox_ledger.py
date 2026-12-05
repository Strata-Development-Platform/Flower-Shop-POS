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
                         retail_checkout=False, retail_pickup=False, retail_taken=False):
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
                    attempt = gateway_attempts.reserve_uat(db, checkout_key=preflight['checkout_key'],
                        merchant=gateway.merchant_id, amount_cents=preflight['amount_cents'],
                        actor=actor, context_hash=preflight['context_hash'])
                    if attempt['status'] == 'pending' and token is not None:
                        return cardpointe_execution.execute(db, gateway, attempt['id'], token=token,
                            expiry=expiry, environment='uat')
                    return attempt
            row = await run_in_threadpool(authorize)
        if row['status'] not in ('approved', 'posted'):
            return JSONResponse({'error': 'Test payment requires review; do not resend.',
                'attempt_id': row['id'], 'payment_status': row['status'], 'order_saved': False}, 409)
        result = await pos.create_order_body(request, deepcopy(body), approved_gateway_attempt=row['id'],
                                             gateway_environment='uat', **options)
        if isinstance(result, Response):
            return JSONResponse({'error': 'Test payment exists but order posting was not confirmed. Recover it before retrying.',
                'attempt_id': row['id'], 'order_saved': False}, 409)
        return result
    except (ValueError, LookupError, sqlite3.Error, OSError):
        return JSONResponse({'error': 'Test checkout outcome could not be confirmed. Resolve the original reference.'}, 409)
