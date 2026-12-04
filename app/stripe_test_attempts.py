"""Durable Stripe test-intent reservations. No routes or ledger posting.

An unknown creation response is never automatically resent. The client secret
is returned once to a trusted caller and is never saved in the database.
"""
if __package__:
    from . import gateway_attempts as attempts
    from . import gateway_recovery_drafts
    from .stripe_gateway import StripeUncertain, verify_test_intent
else:
    import gateway_attempts as attempts
    import gateway_recovery_drafts
    from stripe_gateway import StripeUncertain, verify_test_intent


def validate_checkout(body):
    gateway_recovery_drafts.validate_payload(body)
    def inspect(value):
        if isinstance(value,dict):
            for key,child in value.items():
                if key.lower() in {'client_secret','payment_method','payment_method_id','stripe_token','stripe_payment_method'}:
                    raise ValueError('Stripe credentials are not allowed in the checkout.')
                inspect(child)
        elif isinstance(value,list):
            for child in value:inspect(child)
    inspect(body)


def validate_amount(amount_cents):
    if type(amount_cents) is not int or not 50<=amount_cents<=99999999:
        raise ValueError('Invalid Stripe test payment amount.')


def create(db,gateway,*,checkout_key,actor,context_hash,amount_cents):
    validate_amount(amount_cents)
    merchant=gateway.account_id()
    row=attempts.prepare(db,checkout_key=checkout_key,provider='stripe',merchant=merchant,
        environment='uat',amount_cents=amount_cents,actor=actor,context_hash=context_hash)
    if not attempts.claim(db,row['id']):
        return {'attempt':attempts.get(db,row['id']),'client_secret':None}
    try:
        result=gateway.create_intent(amount_cents=amount_cents,attempt_id=row['id'])
    except StripeUncertain:
        return {'attempt':attempts.record(db,row['id'],status='uncertain'),'client_secret':None}
    row=attempts.record(db,row['id'],status='review',retrieval_ref=result['id'])
    return {'attempt':row,'client_secret':result['client_secret']}


def reconcile(db,gateway,attempt_id):
    row=attempts.get(db,attempt_id)
    if row['provider']!='stripe' or row['environment']!='uat' or row['status'] not in ('review','uncertain','approved'):
        raise ValueError('Only unresolved Stripe test payments can be reconciled.')
    if gateway.account_id()!=row['merchant']:
        raise ValueError('Stripe account does not match the original payment.')
    if row['status']=='approved':
        return row
    if not row['retrieval_ref']:
        return row
    try:
        response=gateway.retrieve_intent(row['retrieval_ref'])
    except StripeUncertain:
        return row
    status=verify_test_intent(response,intent_id=row['retrieval_ref'],attempt_id=row['id'],amount_cents=row['amount_cents'])
    if status!='approved':
        return row
    with attempts.transaction(db):
        current=attempts.get(db,attempt_id)
        if current!=row:
            raise ValueError('Payment changed during Stripe inquiry.')
        db.execute("UPDATE gateway_payment_attempts SET status='approved',updated_at=? WHERE id=?",
                   (attempts.now(),attempt_id))
        return attempts.get(db,attempt_id)
