"""Durable Stripe test-intent reservations. No routes or ledger posting.

An unknown creation response is never automatically resent. The client secret
is returned once to a trusted caller and is never saved in the database.
"""
if __package__:
    from . import gateway_attempts as attempts
    from . import gateway_reversals
    from . import gateway_recovery_drafts
    from .stripe_gateway import StripeUncertain, verify_test_intent
else:
    import gateway_attempts as attempts
    import gateway_reversals
    import gateway_recovery_drafts
    from stripe_gateway import StripeUncertain, verify_test_intent


def validate_checkout(body):
    gateway_recovery_drafts.validate_payload(body)
    def inspect(value):
        if isinstance(value,dict):
            for key,child in value.items():
                # Take Order sends the POS tender code at the top level. Never accept
                # a Stripe payment method object, token or nested credential here.
                if value is body and key=='payment_method' and child=='credit_card':
                    continue
                if key.lower() in {'client_secret','payment_method','payment_method_id','stripe_token','stripe_payment_method'}:
                    raise ValueError('Stripe credentials are not allowed in the checkout.')
                inspect(child)
        elif isinstance(value,list):
            for child in value:inspect(child)
    inspect(body)


def validate_amount(amount_cents):
    if type(amount_cents) is not int or not 50<=amount_cents<=99999999:
        raise ValueError('Invalid Stripe test payment amount.')


def _terminal(db,attempt_id):
    for table in ('stripe_test_terminal_intents','stripe_test_storefront_sessions'):
        if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
                and db.execute(f'SELECT 1 FROM {table} WHERE attempt_id=?',(attempt_id,)).fetchone()):
            return True
    return False


def create(db,gateway,*,checkout_key,actor,context_hash,amount_cents):
    validate_amount(amount_cents)
    merchant=gateway.account_id()
    row=attempts.prepare(db,checkout_key=checkout_key,provider='stripe',merchant=merchant,
        environment='uat',amount_cents=amount_cents,actor=actor,context_hash=context_hash)
    with attempts.transaction(db):
        if _terminal(db,row['id']):
            raise ValueError('This checkout belongs to a terminal test payment.')
        claimed=db.execute("UPDATE gateway_payment_attempts SET status='sending',updated_at=? WHERE id=? AND status='pending'",
                           (attempts.now(),row['id'])).rowcount==1
        if not claimed:
            return {'attempt':attempts.get(db,row['id']),'client_secret':None}
    try:
        result=gateway.create_intent(amount_cents=amount_cents,attempt_id=row['id'])
    except StripeUncertain:
        return {'attempt':attempts.record(db,row['id'],status='uncertain'),'client_secret':None}
    row=attempts.record(db,row['id'],status='review',retrieval_ref=result['id'])
    return {'attempt':row,'client_secret':result['client_secret']}


def reconcile(db,gateway,attempt_id):
    if _terminal(db,attempt_id):
        raise ValueError('Use terminal test payment recovery for this attempt.')
    row=attempts.get(db,attempt_id)
    if row['provider']!='stripe' or row['environment']!='uat' or row['status'] not in ('review','uncertain','approved','declined'):
        raise ValueError('Only unresolved Stripe test payments can be reconciled.')
    if gateway.account_id()!=row['merchant']:
        raise ValueError('Stripe account does not match the original payment.')
    if row['status'] in ('approved','declined'):
        return row
    if not row['retrieval_ref']:
        return row
    try:
        response=gateway.retrieve_intent(row['retrieval_ref'])
    except StripeUncertain:
        return row
    status=verify_test_intent(response,intent_id=row['retrieval_ref'],attempt_id=row['id'],amount_cents=row['amount_cents'])
    if status not in ('approved','canceled'):
        return row
    with attempts.transaction(db):
        current=attempts.get(db,attempt_id)
        if current!=row:
            raise ValueError('Payment changed during Stripe inquiry.')
        db.execute("UPDATE gateway_payment_attempts SET status=?,updated_at=? WHERE id=?",
                   ('approved' if status=='approved' else 'declined',attempts.now(),attempt_id))
        if status == 'approved':
            attempts.card_display.save(db, attempt_id, attempts.card_display.stripe(response))
        reversal=gateway_reversals.get(db,attempt_id)
        if reversal and status=='canceled':
            db.execute("UPDATE gateway_reversals SET status='verified',retrieval_ref=?,updated_at=? WHERE attempt_id=?",
                       (row['retrieval_ref'],attempts.now(),attempt_id))
        elif reversal and status=='approved':
            db.execute("UPDATE gateway_reversals SET status='review',updated_at=? WHERE attempt_id=?",
                       (attempts.now(),attempt_id))
        return attempts.get(db,attempt_id)


def cancel(db,gateway,attempt_id,actor):
    """Reserve a test cancellation once; callers must hold the Stripe config lock."""
    import uuid
    if _terminal(db,attempt_id):
        raise ValueError('Use terminal test payment recovery for this attempt.')
    row=attempts.get(db,attempt_id)
    if (row['provider']!='stripe' or row['environment']!='uat' or row['actor']!=actor
            or row['status'] not in ('review','uncertain') or not row['retrieval_ref']):
        raise ValueError('Only an unresolved Stripe test intent may be canceled.')
    if gateway.account_id()!=row['merchant']:
        raise ValueError('Stripe account does not match the original payment.')
    # Never send a second cancellation for an existing reservation, even after a timeout.
    if gateway_reversals.get(db,attempt_id):
        return reconcile(db,gateway,attempt_id)
    evidence=gateway.retrieve_intent(row['retrieval_ref'])
    state=verify_test_intent(evidence,intent_id=row['retrieval_ref'],attempt_id=row['id'],amount_cents=row['amount_cents'])
    if state in ('approved','canceled'):
        return reconcile(db,gateway,attempt_id)
    # Explicitly require matching identity, test mode, amount and zero received before cancellation.
    if (not isinstance(evidence,dict) or evidence.get('id')!=row['retrieval_ref'] or evidence.get('object')!='payment_intent'
            or evidence.get('livemode') is not False or type(evidence.get('amount')) is not int
            or evidence['amount']!=row['amount_cents'] or evidence.get('currency')!='usd'
            or not isinstance(evidence.get('metadata'),dict) or evidence['metadata'].get('pos_attempt')!=row['id']
            or type(evidence.get('amount_received')) is not int or evidence['amount_received']!=0
            or evidence.get('status') not in ('requires_payment_method','requires_confirmation','requires_action')):
        raise ValueError('Stripe has not verified that this test intent can be canceled.')
    with attempts.transaction(db):
        if attempts.get(db,attempt_id)!=row:raise ValueError('Test payment changed during review.')
        if gateway_reversals.get(db,attempt_id):return attempts.get(db,attempt_id)
        stamp=attempts.now()
        db.execute("INSERT INTO gateway_reversals VALUES(?,?,?,?,?,'sending',NULL,?,?)",
                   (uuid.uuid4().hex,attempt_id,actor,'void',row['amount_cents'],stamp,stamp))
    try:
        gateway.cancel_intent(row['retrieval_ref'],attempt_id=attempt_id)
    except StripeUncertain:
        with attempts.transaction(db):
            db.execute("UPDATE gateway_reversals SET status='uncertain',updated_at=? WHERE attempt_id=? AND status='sending'",
                       (attempts.now(),attempt_id))
        return attempts.get(db,attempt_id)
    return reconcile(db,gateway,attempt_id)
