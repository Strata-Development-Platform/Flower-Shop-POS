"""Durable, test-only reader handoff. No route or production payment wiring.

Callers must hold the Stripe settings lock across each operation, including all
provider reads and writes, so credentials and reader assignments cannot change.
A sending/uncertain action is never resent and occupies the reader until the
matching intent is independently verified as succeeded or canceled.
"""
import re
import sqlite3
import uuid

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
INTENT_SCHEMA = """CREATE TABLE IF NOT EXISTS stripe_test_terminal_intents (
    attempt_id TEXT PRIMARY KEY REFERENCES gateway_payment_attempts(id),
    register_id TEXT NOT NULL
)"""
CANCEL_SCHEMA = """CREATE TABLE IF NOT EXISTS stripe_test_terminal_cancellations (
    attempt_id TEXT PRIMARY KEY REFERENCES gateway_payment_attempts(id),
    reader_state TEXT NOT NULL CHECK(reader_state IN ('none','sending','uncertain','verified')),
    intent_state TEXT NOT NULL CHECK(intent_state IN ('none','sending','uncertain','verified')),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
)"""
READER_INDEX = """CREATE UNIQUE INDEX IF NOT EXISTS stripe_test_reader_active
ON stripe_test_reader_actions(account_id,reader_id) WHERE status <> 'verified'"""


def initialize(db):
    db.execute(INTENT_SCHEMA)
    db.execute(CANCEL_SCHEMA)
    db.execute(SCHEMA)
    db.execute(READER_INDEX)


def get(db, attempt_id):
    cursor=db.execute('SELECT * FROM stripe_test_reader_actions WHERE attempt_id=?',(attempt_id,))
    row=cursor.fetchone()
    return dict(zip((col[0] for col in cursor.description),row)) if row else None


def create_intent(db,gateway,*,checkout_key,actor,context_hash,amount_cents,register_id,config):
    """Create once after durable reservation; caller holds Stripe settings lock."""
    config=stripe_terminal_config.validate(config)
    if (not isinstance(checkout_key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',checkout_key)
            or not isinstance(actor,str) or not 1<=len(actor)<=128 or not actor.isprintable()
            or not isinstance(context_hash,str) or not re.fullmatch(r'[a-f0-9]{64}',context_hash)
            or type(amount_cents) is not int or not 50<=amount_cents<=99999999
            or not isinstance(register_id,str) or register_id not in config['registers']):
        raise ValueError('Invalid terminal test payment context.')
    merchant=gateway.account_id()
    if merchant!=config['account_id']:
        raise ValueError('Stripe test account does not match the reader assignment.')
    with attempts.transaction(db):
        matches=db.execute('SELECT id FROM gateway_payment_attempts WHERE checkout_key=? ORDER BY created_at', (checkout_key,)).fetchall()
        if matches:
            if len(matches)!=1:
                raise ValueError('Ambiguous test payment reference.')
            row=attempts.get(db,matches[0][0])
            marker=db.execute('SELECT register_id FROM stripe_test_terminal_intents WHERE attempt_id=?',(row['id'],)).fetchone()
            if (not marker or marker[0]!=register_id or (row['provider'],row['merchant'],row['environment'],row['actor'],row['context_hash'],row['amount_cents'])
                    !=('stripe',merchant,'uat',actor,context_hash,amount_cents)):
                raise ValueError('This checkout belongs to a different payment context.')
            return row
        if not db.execute('SELECT 1 FROM registers WHERE id=? AND active',(register_id,)).fetchone():
            raise ValueError('The register is not active.')
        for table in ('checkout_requests','account_collection_requests'):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                if db.execute(f'SELECT 1 FROM {table} WHERE request_key=?',(checkout_key,)).fetchone():
                    raise ValueError('This checkout is already recorded.')
        attempt_id=uuid.uuid4().hex
        stamp=attempts.now()
        db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
            VALUES(?,?,'stripe',?,'uat',?,?,?,'sending',?,?)""",
            (attempt_id,checkout_key,merchant,amount_cents,actor,context_hash,stamp,stamp))
        db.execute('INSERT INTO stripe_test_terminal_intents VALUES (?,?)',(attempt_id,register_id))
    try:
        result=gateway.create_terminal_intent(amount_cents=amount_cents,attempt_id=attempt_id)
    except StripeUncertain:
        return attempts.record(db,attempt_id,status='uncertain')
    return attempts.record(db,attempt_id,status='review',retrieval_ref=result['id'])


def recover_intent(db,gateway,*,attempt_id,actor,intent_id):
    """Attach a supplied ID only after Stripe verifies exact pending test evidence."""
    row=attempts.get(db,attempt_id)
    marker=db.execute('SELECT 1 FROM stripe_test_terminal_intents WHERE attempt_id=?',(attempt_id,)).fetchone()
    if (not marker or row['provider']!='stripe' or row['environment']!='uat' or row['actor']!=actor
            or row['status'] not in ('sending','uncertain') or row['retrieval_ref']):
        raise ValueError('Only a terminal test intent with an unknown reference can be recovered.')
    if gateway.account_id()!=row['merchant']:
        raise ValueError('Stripe account does not match the original payment.')
    if not isinstance(intent_id,str) or not re.fullmatch(r'pi_[A-Za-z0-9]{8,128}',intent_id):
        raise ValueError('Invalid Stripe payment reference.')
    evidence=gateway.retrieve_intent(intent_id)
    if not _pending(evidence,{**row,'retrieval_ref':intent_id}):
        raise ValueError('Stripe did not verify the matching pending terminal test intent.')
    with attempts.transaction(db):
        if attempts.get(db,attempt_id)!=row:
            raise ValueError('Payment changed during recovery.')
        db.execute("UPDATE gateway_payment_attempts SET status='review',retrieval_ref=?,updated_at=? WHERE id=?",
                   (intent_id,attempts.now(),attempt_id))
        return attempts.get(db,attempt_id)


def _identity(db,gateway,attempt_id,actor):
    row=attempts.get(db,attempt_id)
    if (row['provider']!='stripe' or row['environment']!='uat' or row['actor']!=actor
            or row['status'] not in ('review','uncertain','approved','declined')
            or not row['retrieval_ref']):
        raise ValueError('A matching Stripe test payment is required.')
    if gateway.account_id()!=row['merchant']:
        raise ValueError('Stripe account does not match the original payment.')
    if not db.execute('SELECT 1 FROM stripe_test_terminal_intents WHERE attempt_id=?',(attempt_id,)).fetchone():
        raise ValueError('This is not a terminal test payment.')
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
    if db.execute('SELECT 1 FROM stripe_test_terminal_cancellations WHERE attempt_id=?',(attempt_id,)).fetchone():
        raise ValueError('This terminal payment is being canceled or reviewed.')
    if db.execute('SELECT register_id FROM stripe_test_terminal_intents WHERE attempt_id=?',(attempt_id,)).fetchone()[0]!=register_id:
        raise ValueError('The terminal payment belongs to another register.')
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
        if db.execute('SELECT 1 FROM stripe_test_terminal_cancellations WHERE attempt_id=?',(attempt_id,)).fetchone():
            raise ValueError('This terminal payment is being canceled or reviewed.')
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
        if outcome == 'approved' and row['status'] != 'approved':
            attempts.card_display.save(db, attempt_id, attempts.card_display.stripe(evidence))
        db.execute("UPDATE stripe_test_reader_actions SET status='verified',updated_at=? WHERE attempt_id=?",
                   (attempts.now(),attempt_id))
        return get(db,attempt_id)


def cancellation(db,attempt_id):
    cursor=db.execute('SELECT * FROM stripe_test_terminal_cancellations WHERE attempt_id=?',(attempt_id,))
    row=cursor.fetchone()
    return dict(zip((col[0] for col in cursor.description),row)) if row else None


def _reader_state(evidence,action,*,allow_idle):
    if (not isinstance(evidence,dict) or evidence.get('object')!='terminal.reader'
            or evidence.get('livemode') is not False or evidence.get('id')!=action['reader_id']):
        return 'unknown'
    current=evidence.get('action')
    if current is None:
        return 'stopped' if allow_idle else 'unknown'
    if (not isinstance(current,dict) or current.get('type')!='process_payment_intent'
            or not isinstance(current.get('process_payment_intent'),dict)
            or current['process_payment_intent'].get('payment_intent')!=action['intent_id']):
        return 'unknown'
    if current.get('status')=='in_progress':return 'in_progress'
    if current.get('status')=='failed':return 'stopped'
    return 'unknown'


def cancel(db,gateway,*,attempt_id,actor):
    """Cancel an isolated test payment once; caller holds the Stripe settings lock.

    A reader action is canceled only after observing the matching active action.
    Reader cancellation targets the current reader action, so this test service
    requires exclusive control of the reader by this POS. An unknown outcome is
    never resent; both reader and intent must be independently rechecked.
    """
    row=_identity(db,gateway,attempt_id,actor)
    action=get(db,attempt_id)
    if action and (action['account_id']!=row['merchant'] or action['intent_id']!=row['retrieval_ref']):
        raise ValueError('The reader action does not match this payment.')
    existing=cancellation(db,attempt_id)
    if not existing:
        if row['status'] not in ('review','uncertain'):
            raise ValueError('Only an unresolved test payment may be canceled.')
        with attempts.transaction(db):
            if attempts.get(db,attempt_id)!=row or get(db,attempt_id)!=action:
                raise ValueError('Payment changed during cancellation review.')
            if not cancellation(db,attempt_id):
                stamp=attempts.now()
                db.execute('INSERT INTO stripe_test_terminal_cancellations VALUES(?,?,?,?,?)',
                           (attempt_id,'none' if action else 'verified','none',stamp,stamp))
    record=cancellation(db,attempt_id)
    if record['intent_state']=='verified':return record
    if action and record['reader_state']!='verified':
        try:
            state=_reader_state(gateway.retrieve_reader(action['reader_id']),action,
                                allow_idle=record['reader_state'] in ('sending','uncertain'))
        except StripeUncertain:
            return record
        if state=='in_progress' and record['reader_state']=='none':
            with attempts.transaction(db):
                if cancellation(db,attempt_id)!=record:raise ValueError('Cancellation changed during review.')
                db.execute("UPDATE stripe_test_terminal_cancellations SET reader_state='sending',updated_at=? WHERE attempt_id=?",
                           (attempts.now(),attempt_id))
            try:
                gateway.cancel_reader_action(action['reader_id'],attempt_id=attempt_id)
            except StripeUncertain:
                with attempts.transaction(db):
                    db.execute("UPDATE stripe_test_terminal_cancellations SET reader_state='uncertain',updated_at=? WHERE attempt_id=? AND reader_state='sending'",
                               (attempts.now(),attempt_id))
            record=cancellation(db,attempt_id)
            try:state=_reader_state(gateway.retrieve_reader(action['reader_id']),action,allow_idle=True)
            except StripeUncertain:return record
        if state!='stopped':return cancellation(db,attempt_id)
        with attempts.transaction(db):
            if cancellation(db,attempt_id)!=record:raise ValueError('Cancellation changed during review.')
            db.execute("UPDATE stripe_test_terminal_cancellations SET reader_state='verified',updated_at=? WHERE attempt_id=?",
                       (attempts.now(),attempt_id))
        record=cancellation(db,attempt_id)
    try:evidence=gateway.retrieve_intent(row['retrieval_ref'])
    except StripeUncertain:return record
    outcome=verify_terminal_test_intent(evidence,intent_id=row['retrieval_ref'],attempt_id=attempt_id,amount_cents=row['amount_cents'])
    if outcome=='approved':
        if action:reconcile(db,gateway,attempt_id=attempt_id,actor=actor)
        return cancellation(db,attempt_id)
    if outcome!='canceled' and record['intent_state']=='none':
        if not _pending(evidence,row):return record
        with attempts.transaction(db):
            if cancellation(db,attempt_id)!=record or attempts.get(db,attempt_id)!=row:
                raise ValueError('Payment changed during cancellation review.')
            db.execute("UPDATE stripe_test_terminal_cancellations SET intent_state='sending',updated_at=? WHERE attempt_id=?",
                       (attempts.now(),attempt_id))
        try:gateway.cancel_intent(row['retrieval_ref'],attempt_id=attempt_id)
        except StripeUncertain:
            with attempts.transaction(db):
                db.execute("UPDATE stripe_test_terminal_cancellations SET intent_state='uncertain',updated_at=? WHERE attempt_id=? AND intent_state='sending'",
                           (attempts.now(),attempt_id))
        record=cancellation(db,attempt_id)
        try:evidence=gateway.retrieve_intent(row['retrieval_ref'])
        except StripeUncertain:return record
        outcome=verify_terminal_test_intent(evidence,intent_id=row['retrieval_ref'],attempt_id=attempt_id,amount_cents=row['amount_cents'])
    if outcome=='approved':
        if action:reconcile(db,gateway,attempt_id=attempt_id,actor=actor)
        return cancellation(db,attempt_id)
    if outcome!='canceled':return cancellation(db,attempt_id)
    with attempts.transaction(db):
        if attempts.get(db,attempt_id)!=row or cancellation(db,attempt_id)!=record or get(db,attempt_id)!=action:
            raise ValueError('Payment changed during cancellation verification.')
        db.execute("UPDATE gateway_payment_attempts SET status='declined',updated_at=? WHERE id=?",(attempts.now(),attempt_id))
        if action:
            db.execute("UPDATE stripe_test_reader_actions SET status='verified',updated_at=? WHERE attempt_id=?",(attempts.now(),attempt_id))
        db.execute("UPDATE stripe_test_terminal_cancellations SET intent_state='verified',updated_at=? WHERE attempt_id=?",(attempts.now(),attempt_id))
        return cancellation(db,attempt_id)
