"""Conservative evidence checks before leaving CardPointe sandbox mode.

The caller must hold the gateway configuration lock throughout checking and
switching modes, so an authorization cannot race the check. This module does
not perform a switch, make network calls, or mutate accounting data.
"""
import re

MODE_SCHEMA = """CREATE TABLE IF NOT EXISTS cardpointe_environment (
    id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL CHECK(mode IN ('uat','production'))
)"""


def initialize(db):
    db.execute(MODE_SCHEMA)
    db.execute("INSERT OR IGNORE INTO cardpointe_environment VALUES(1,'production')")


def mode(db):
    row = db.execute('SELECT mode FROM cardpointe_environment WHERE id=1').fetchone()
    if not row or row[0] not in ('uat', 'production'):
        raise ValueError('CardPointe environment unavailable.')
    return row[0]


def switch(db, target):
    """Switch inside a write transaction while holding the gateway lock."""
    if not db.in_transaction:
        raise ValueError('Environment changes require a write transaction.')
    if target not in ('uat', 'production'):
        raise ValueError('Choose sandbox or production.')
    current = mode(db)
    if current == target:
        return
    if current == 'uat' and blockers(db):
        raise ValueError('Resolve sandbox payments and test-account credit, refund test sales and remove test orders before switching.')
    if current == 'production':
        pending = db.execute("""SELECT 1 FROM gateway_payment_attempts WHERE provider='cardpointe'
            AND environment='production' AND status IN ('pending','sending','uncertain','review','approved')
            AND NOT (status='approved' AND EXISTS (
                SELECT 1 FROM gateway_reversals v WHERE v.attempt_id=gateway_payment_attempts.id
                AND v.status='verified' AND v.amount_cents=gateway_payment_attempts.amount_cents)) LIMIT 1""").fetchone()
        pending_refund = db.execute("""SELECT 1 FROM gateway_refund_intents r
            JOIN gateway_payment_attempts a ON a.id=r.attempt_id WHERE a.provider='cardpointe'
            AND a.environment='production' AND r.status!='posted' LIMIT 1""").fetchone()
        if pending or pending_refund:
            raise ValueError('Resolve outstanding production payments and refunds before switching.')
    db.execute('UPDATE cardpointe_environment SET mode=? WHERE id=1', (target,))


def blockers(db):
    """Return sandbox attempts that still need review, refund, or order removal."""
    rows = db.execute("""SELECT id,status,ledger_key,amount_cents FROM gateway_payment_attempts
        WHERE provider='cardpointe' AND environment='uat' AND status!='declined'
        ORDER BY created_at,id""").fetchall()
    problems = []
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_test_account_orders'").fetchone():
        for (eid,) in db.execute('''SELECT t.entity_id FROM cardpointe_test_account_orders t
                LEFT JOIN refunded_order_removals r ON r.entity_id=t.entity_id WHERE r.entity_id IS NULL'''):
            problems.append({'entity_id':eid,'reason':'remove_test_account_order'})
    if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_test_accounts'").fetchone()
            and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='store_credit_entries'").fetchone()):
        for (cid,) in db.execute('''SELECT t.customer_id FROM cardpointe_test_accounts t
                JOIN store_credit_entries s ON s.customer_id=t.customer_id
                GROUP BY t.customer_id HAVING COALESCE(SUM(s.cents),0)!=0'''):
            problems.append({'customer_id':cid,'reason':'clear_test_account_credit'})
    for attempt_id, status, ledger_key, amount in rows:
        if status != 'posted':
            reversal = db.execute("SELECT status,amount_cents FROM gateway_reversals WHERE attempt_id=?", (attempt_id,)).fetchone()
            if status == 'approved' and reversal and tuple(reversal) == ('verified', amount):
                continue
            problems.append({'attempt_id': attempt_id, 'reason': 'resolve_payment'})
            continue
        if isinstance(ledger_key,str) and ledger_key.startswith('account:'):
            key=ledger_key[8:]
            allocations=db.execute('''SELECT c.id,c.entity_id,c.cents,c.fee_cents,c.fee_tax_cents
                FROM invoice_collections c JOIN cardpointe_test_account_orders t ON t.entity_id=c.entity_id
                JOIN cardpointe_test_accounts a ON a.customer_id=t.customer_id
                JOIN orders o ON o.entity_id=t.entity_id AND o.customer_id=t.customer_id
                WHERE c.account_request_key=? AND c.method='credit_card' ''',(key,)).fetchall()
            total=db.execute('''SELECT count(*),COALESCE(SUM(cents+fee_cents+fee_tax_cents),0)
                FROM invoice_collections WHERE account_request_key=?''',(key,)).fetchone()
            if len(allocations)!=1 or tuple(total)!=(1,amount):
                problems.append({'attempt_id':attempt_id,'reason':'review_ledger'})
                continue
            pending=db.execute("SELECT 1 FROM gateway_collection_refund_intents WHERE attempt_id=? AND status!='posted' LIMIT 1",(attempt_id,)).fetchone()
            refunded=db.execute('''SELECT COALESCE(SUM(g.amount_cents),0) FROM gateway_collection_refund_intents g
                JOIN invoice_adjustments r ON r.id=g.adjustment_id AND r.collection_id=g.collection_id
                AND r.entity_id=g.entity_id AND r.kind='refund' AND r.cents=g.principal_cents
                AND r.fee_cents=g.fee_cents AND r.fee_tax_cents=g.tax_cents
                WHERE g.attempt_id=? AND g.status='posted' ''',(attempt_id,)).fetchone()[0]
            if pending or refunded!=amount:
                problems.append({'attempt_id':attempt_id,'reason':'refund_payment'})
            continue
        if not isinstance(ledger_key, str) or not re.fullmatch(r'payments:[1-9][0-9]*', ledger_key):
            problems.append({'attempt_id': attempt_id, 'reason': 'review_ledger'})
            continue
        payment_id = int(ledger_key[9:])
        payment = db.execute('SELECT entity_id FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not payment:
            problems.append({'attempt_id': attempt_id, 'reason': 'review_ledger'})
            continue
        pending_refund = db.execute("""SELECT 1 FROM gateway_refund_intents
            WHERE attempt_id=? AND status!='posted' LIMIT 1""", (attempt_id,)).fetchone()
        refunded = db.execute("""SELECT COALESCE(SUM(g.amount_cents),0) FROM gateway_refund_intents g
            JOIN checkout_refunds r ON r.id=g.refund_id AND r.payment_id=g.payment_id AND r.cents=g.amount_cents
            WHERE g.attempt_id=? AND g.payment_id=? AND g.status='posted'""", (attempt_id, payment_id)).fetchone()[0]
        if pending_refund or refunded != amount:
            problems.append({'attempt_id': attempt_id, 'reason': 'refund_payment'})
        if not db.execute('SELECT 1 FROM refunded_order_removals WHERE entity_id=?', (payment[0],)).fetchone():
            problems.append({'attempt_id': attempt_id, 'reason': 'remove_order'})
    return problems
