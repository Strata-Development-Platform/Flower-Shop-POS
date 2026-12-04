"""Internal, test-only Stripe card entry for an authoritative POS preflight.

No route, live funds, card data, or sales-ledger posting is provided here.
The trusted caller must authenticate the staff member, compute preflight on the
server, and hold the Stripe settings lock while using this service. Never pass
a client-supplied preflight or actor directly into this internal adapter.
"""
import re

if __package__:
    from . import gateway_attempts as attempts, stripe_test_attempts
else:
    import gateway_attempts as attempts
    import stripe_test_attempts


def _preflight(preflight,actor):
    if (not isinstance(preflight,dict) or preflight.get('ok') is not True
            or preflight.get('charged') is not False or preflight.get('saved') is not False
            or not isinstance(actor,str) or not re.fullmatch(r'[1-9][0-9]{0,17}',actor)):
        raise ValueError('An authenticated, unpaid POS checkout preflight is required.')
    key=preflight.get('checkout_key')
    digest=preflight.get('context_hash')
    amount=preflight.get('amount_cents')
    if (not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',key)
            or not isinstance(digest,str) or not re.fullmatch(r'[a-f0-9]{64}',digest)):
        raise ValueError('Invalid POS checkout preflight.')
    stripe_test_attempts.validate_amount(amount)
    return key,digest,amount


def create(db,gateway,*,preflight,actor):
    """Reserve one card-entry intent for the validated POS checkout."""
    key,digest,amount=_preflight(preflight,actor)
    return stripe_test_attempts.create(db,gateway,checkout_key=key,actor=actor,
        context_hash=digest,amount_cents=amount)


def reconcile(db,gateway,*,preflight,actor,attempt_id):
    """Verify processor evidence against the same POS preflight and staff user."""
    key,digest,amount=_preflight(preflight,actor)
    row=attempts.get(db,attempt_id)
    if ((row['provider'],row['environment'],row['checkout_key'],row['actor'],row['context_hash'],row['amount_cents'])
            !=('stripe','uat',key,actor,digest,amount)):
        raise ValueError('Stripe test payment does not match the POS checkout.')
    return stripe_test_attempts.reconcile(db,gateway,attempt_id)
