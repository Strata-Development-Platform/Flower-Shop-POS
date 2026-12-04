"""Durable, test-only reader handoff. No route or production payment wiring.

Callers must hold the Stripe settings lock across each operation, including all
provider reads and writes, so credentials and reader assignments cannot change.
A sending/uncertain action is never resent and occupies the reader until the
matching intent is independently verified as succeeded or canceled.
"""
import re
import sqlite3

if __package__:
    from . import gateway_attempts as attempts, stripe_terminal_config
    from .stripe_gateway import StripeUncertain, verify_terminal_test_intent
else:
    import gateway_attempts as attempts
    import stripe_terminal_config
    from stripe_gateway import StripeUncertain, verify_terminal_test_intent

SCHEMA = """CREATE TABLE IF NOT EXISTS stripe_test_reader_actions (
    attempt_id TEXT PRIMARY KEY REFERENCES gateway_payment_attempts(id),
    account_id TEXT NOT NULL, reader_id TEXT NOT NULL, intent_id TEXT NOT NULL,
    register_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sending','uncertain','review','verified')),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
)"""
READER_INDEX = """CREATE UNIQUE INDEX IF NOT EXISTS stripe_test_reader_active
ON stripe_test_reader_actions(account_id,reader_id) WHERE status <> 'verified'"""


def initialize(db):
    db.execute(SCHEMA)
    db.execute(READER_INDEX)


def get(db, attempt_id):
    cursor=db.execute('SELECT * FROM stripe_test_reader_actions WHERE attempt_id=?',(attempt_id,))
    row=cursor.fetchone()
    return dict(zip((col[0] for col in cursor.description),row)) if row else None


def _identity(db,gateway,attempt_id,actor):
    row=attempts.get(db,attempt_id)
    if (row['provider']!='stripe' or row['environment']!='uat' or row['actor']!=actor
            or row['status'] not in ('review','uncertain','approved','declined')
            or not row['retrieval_ref']):
        raise ValueError('A matching Stripe test payment is required.')
    if gateway.account_id()!=row['merchant']:
        raise ValueError('Stripe account does not match the original payment.')
    return row


def _pending(evidence,row):
    return (isinstance(evidence,dict) and evidence.get('object')=='payment_intent'
        and evidence.get('id')==row['retrieval_ref'] and evidence.get('livemode') is False
        and type(evidence.get('amount')) is int and evidence['amount']==row['amount_cents']
        and type(evidence.get('amount_received')) is int and evidence['amount_received']==0
        and evidence.get('currency')=='usd' and evidence.get('status')=='requires_payment_method'
        and evidence.get('payment_method_types')==['card_present'] and evidence.get('capture_method')=='automatic'
        and isinstance(evidence.get('metadata'),dict) and evidence['metadata'].get('pos_attempt')==row['id'])


def send(db,gateway,*,attempt_id,actor,register_id,config):
    """Reserve and hand off once. The caller owns the Stripe settings lock."""
    config=stripe_terminal_config.validate(config)
    if not isinstance(register_id,str) or not re.fullmatch(r'[1-9][0-9]{0,9}',register_id):
        raise ValueError('Invalid register.')
    row=_identity(db,gateway,attempt_id,actor)
    existing=get(db,attempt_id)
    if existing:
        if existing['register_id']!=register_id or existing['account_id']!=row['merchant']:
            raise ValueError('The reader action belongs to another register or account.')
        return existing
    reader=config['registers'].get(register_id)
    if config['account_id']!=row['merchant'] or not reader:
        raise ValueError('A reader assigned to this test account and register is required.')
    if row['status']!='review':
        raise ValueError('This payment is not ready for a reader.')
    discovery=gateway.list_readers()
    if not any(item['id']==reader and item['supported'] and item['status']=='online' for item in discovery['readers']):
        raise ValueError('The assigned test reader is unavailable or unsupported.')
    if not _pending(gateway.retrieve_intent(row['retrieval_ref']),row):
        raise ValueError('Stripe has not verified a matching pending card-present test payment.')
    with attempts.transaction(db):
        if attempts.get(db,attempt_id)!=row:
            raise ValueError('Payment changed during reader verification.')
        if not db.execute('SELECT 1 FROM registers WHERE id=? AND active', (register_id,)).fetchone():
            raise ValueError('The register is no longer active.')
        existing=get(db,attempt_id)
        if existing:
            if existing['register_id']!=register_id or existing['account_id']!=row['merchant']:
                raise ValueError('The reader action belongs to another register or account.')
            return existing
        stamp=attempts.now()
        try:
            db.execute("INSERT INTO stripe_test_reader_actions VALUES(?,?,?,?,?,'sending',?,?)",
                       (attempt_id,row['merchant'],reader,row['retrieval_ref'],register_id,stamp,stamp))
        except sqlite3.IntegrityError:
            raise ValueError('The reader has an unresolved test payment.') from None
    try:
        gateway.process_terminal_intent(reader_id=reader,intent_id=row['retrieval_ref'],attempt_id=attempt_id)
        state='review'
    except StripeUncertain:
        state='uncertain'
    with attempts.transaction(db):
        db.execute("UPDATE stripe_test_reader_actions SET status=?,updated_at=? WHERE attempt_id=? AND status='sending'",
                   (state,attempts.now(),attempt_id))
        return get(db,attempt_id)


def reconcile(db,gateway,*,attempt_id,actor):
    """Release a reader only after matching, independently retrieved intent evidence."""
    row=_identity(db,gateway,attempt_id,actor)
    action=get(db,attempt_id)
    if not action or action['account_id']!=row['merchant'] or action['intent_id']!=row['retrieval_ref']:
        raise ValueError('The reader action does not match this payment.')
    if action['status']=='verified':
        return action
    try:
        evidence=gateway.retrieve_intent(row['retrieval_ref'])
    except StripeUncertain:
        return action
    outcome=verify_terminal_test_intent(evidence,intent_id=row['retrieval_ref'],attempt_id=attempt_id,amount_cents=row['amount_cents'])
    if outcome not in ('approved','canceled'):
        return action
    with attempts.transaction(db):
        if attempts.get(db,attempt_id)!=row or get(db,attempt_id)!=action:
            raise ValueError('Payment changed during reader reconciliation.')
        if row['status'] in ('approved','declined') and row['status']!=('approved' if outcome=='approved' else 'declined'):
            raise ValueError('Payment outcome conflicts with existing evidence.')
        db.execute('UPDATE gateway_payment_attempts SET status=?,updated_at=? WHERE id=?',
                   ('approved' if outcome=='approved' else 'declined',attempts.now(),attempt_id))
        db.execute("UPDATE stripe_test_reader_actions SET status='verified',updated_at=? WHERE attempt_id=?",
                   (attempts.now(),attempt_id))
        return get(db,attempt_id)
