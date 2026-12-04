"""Internal Stripe-hosted storefront sandbox checkout. No public routes or ledger posting.

Callers must hold the Stripe settings lock while creating or reconciling. Each
quote gets at most one provider request; unknown outcomes are never resent.
"""
import re
import time
import uuid

if __package__:
    from . import gateway_attempts as attempts, storefront_payments
    from .stripe_gateway import StripeUncertain, verify_test_checkout_session, valid_test_checkout_url
else:
    import gateway_attempts as attempts
    import storefront_payments
    from stripe_gateway import StripeUncertain, verify_test_checkout_session, valid_test_checkout_url

SCHEMA="""CREATE TABLE IF NOT EXISTS stripe_test_storefront_sessions (
    attempt_id TEXT PRIMARY KEY REFERENCES gateway_payment_attempts(id),
    session_id TEXT UNIQUE
)"""


def create(db,gateway,*,request_key,secret,return_origin):
    """Return a hosted URL once, never persist it or card details."""
    merchant=gateway.account_id()
    with attempts.transaction(db):
        quote=storefront_payments.session(db,request_key,secret)
        matches=db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=?',(request_key,)).fetchall()
        if matches:
            if len(matches)!=1:raise ValueError('Ambiguous checkout evidence.')
            row=attempts.get(db,matches[0][0])
            marker=db.execute('SELECT session_id FROM stripe_test_storefront_sessions WHERE attempt_id=?',(row['id'],)).fetchone()
            if (not marker or (row['provider'],row['environment'],row['merchant'],row['actor'],row['amount_cents'],row['context_hash'])!=
                    ('stripe','uat',merchant,str(quote['actor']),quote['amount_cents'],quote['digest'])):
                raise ValueError('Checkout belongs to a different payment context.')
            return {'attempt':row,'url':None}
        if quote['expires']<int(time.time()):raise ValueError('Checkout quote expired.')
        if type(quote['amount_cents']) is not int or not 50<=quote['amount_cents']<=250000:
            raise ValueError('Invalid checkout amount.')
        for table in ('checkout_requests','account_collection_requests'):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                if db.execute(f'SELECT 1 FROM {table} WHERE request_key=?',(request_key,)).fetchone():
                    raise ValueError('Checkout is already recorded.')
        attempt_id=uuid.uuid4().hex
        stamp=attempts.now()
        db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
            VALUES(?,?,'stripe',?,'uat',?,?,?,'sending',?,?)""",
            (attempt_id,request_key,merchant,quote['amount_cents'],str(quote['actor']),quote['digest'],stamp,stamp))
        db.execute('INSERT INTO stripe_test_storefront_sessions VALUES (?,NULL)',(attempt_id,))
    try:session=gateway.create_storefront_session(amount_cents=quote['amount_cents'],attempt_id=attempt_id,return_origin=return_origin)
    except StripeUncertain:
        return {'attempt':attempts.record(db,attempt_id,status='uncertain'),'url':None}
    with attempts.transaction(db):
        row=attempts.get(db,attempt_id)
        if row['status']!='sending':raise ValueError('Checkout changed during session creation.')
        db.execute('UPDATE stripe_test_storefront_sessions SET session_id=? WHERE attempt_id=?',(session['id'],attempt_id))
        db.execute("UPDATE gateway_payment_attempts SET status='review',retrieval_ref=?,updated_at=? WHERE id=?",
                   (session['id'],attempts.now(),attempt_id))
        return {'attempt':attempts.get(db,attempt_id),'url':session['url']}


def reconcile(db,gateway,*,request_key,secret):
    """Read Stripe directly; a browser redirect is never proof of payment."""
    quote=storefront_payments.session(db,request_key,secret)
    rows=db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=?',(request_key,)).fetchall()
    if len(rows)!=1:raise ValueError('Checkout evidence is unavailable.')
    row=attempts.get(db,rows[0][0])
    marker=db.execute('SELECT session_id FROM stripe_test_storefront_sessions WHERE attempt_id=?',(row['id'],)).fetchone()
    if (not marker or not marker[0] or row['retrieval_ref']!=marker[0]
            or (row['provider'],row['environment'],row['actor'],row['amount_cents'],row['context_hash'])!=
               ('stripe','uat',str(quote['actor']),quote['amount_cents'],quote['digest'])):
        raise ValueError('Checkout evidence does not match this quote.')
    if gateway.account_id()!=row['merchant']:raise ValueError('Stripe account does not match the checkout.')
    if row['status'] in ('approved','declined'):return row
    if row['status'] not in ('review','uncertain'):raise ValueError('Checkout cannot be reconciled.')
    try:evidence=gateway.retrieve_storefront_session(marker[0])
    except StripeUncertain:return row
    status=verify_test_checkout_session(evidence,session_id=marker[0],attempt_id=row['id'],amount_cents=row['amount_cents'])
    if status not in ('paid','expired'):return row
    with attempts.transaction(db):
        if attempts.get(db,row['id'])!=row:raise ValueError('Checkout changed during reconciliation.')
        db.execute('UPDATE gateway_payment_attempts SET status=?,updated_at=? WHERE id=?',
                   ('approved' if status=='paid' else 'declined',attempts.now(),row['id']))
        return attempts.get(db,row['id'])


def resume(db,gateway,*,request_key,secret):
    """Recover a still-open hosted URL without creating another Stripe session."""
    quote=storefront_payments.session(db,request_key,secret)
    if quote['expires']<int(time.time()):raise ValueError('Checkout quote expired.')
    rows=db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=?',(request_key,)).fetchall()
    if len(rows)!=1:raise ValueError('Checkout evidence is unavailable.')
    row=attempts.get(db,rows[0][0])
    marker=db.execute('SELECT session_id FROM stripe_test_storefront_sessions WHERE attempt_id=?',(row['id'],)).fetchone()
    if (not marker or not marker[0] or row['retrieval_ref']!=marker[0] or row['status']!='review'
            or (row['provider'],row['environment'],row['actor'],row['amount_cents'],row['context_hash'])!=
               ('stripe','uat',str(quote['actor']),quote['amount_cents'],quote['digest'])):
        raise ValueError('Checkout cannot be resumed.')
    if gateway.account_id()!=row['merchant']:raise ValueError('Stripe account does not match the checkout.')
    evidence=gateway.retrieve_storefront_session(marker[0])
    if (verify_test_checkout_session(evidence,session_id=marker[0],attempt_id=row['id'],amount_cents=row['amount_cents'])!='open'
            or not valid_test_checkout_url(evidence.get('url'),marker[0])):
        raise ValueError('Stripe checkout is no longer available.')
    return {'attempt':row,'url':evidence['url']}
