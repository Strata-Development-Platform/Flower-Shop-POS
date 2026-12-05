"""Conservative evidence checks before leaving CardPointe sandbox mode.

The caller must hold the gateway configuration lock throughout checking and
switching modes, so an authorization cannot race the check. This module does
not perform a switch, make network calls, or mutate accounting data.
"""
import re


def blockers(db):
    """Return sandbox attempts that still need review, refund, or order removal."""
    rows = db.execute("""SELECT id,status,ledger_key,amount_cents FROM gateway_payment_attempts
        WHERE provider='cardpointe' AND environment='uat' AND status!='declined'
        ORDER BY created_at,id""").fetchall()
    problems = []
    for attempt_id, status, ledger_key, amount in rows:
        if status != 'posted':
            reversal = db.execute("SELECT status FROM gateway_reversals WHERE attempt_id=?", (attempt_id,)).fetchone()
            if status == 'approved' and reversal and reversal[0] == 'verified':
                continue
            problems.append({'attempt_id': attempt_id, 'reason': 'resolve_payment'})
            continue
        if not isinstance(ledger_key, str) or not re.fullmatch(r'payments:[1-9][0-9]*', ledger_key):
            problems.append({'attempt_id': attempt_id, 'reason': 'review_ledger'})
            continue
        payment_id = int(ledger_key[9:])
        payment = db.execute('SELECT entity_id FROM payments WHERE id=?', (payment_id,)).fetchone()
        if not payment:
            problems.append({'attempt_id': attempt_id, 'reason': 'review_ledger'})
            continue
        refunded = db.execute("""SELECT COALESCE(SUM(amount_cents),0) FROM gateway_refund_intents
            WHERE attempt_id=? AND payment_id=? AND status='posted'""", (attempt_id, payment_id)).fetchone()[0]
        if refunded != amount:
            problems.append({'attempt_id': attempt_id, 'reason': 'refund_payment'})
        if not db.execute('SELECT 1 FROM refunded_order_removals WHERE entity_id=?', (payment[0],)).fetchone():
            problems.append({'attempt_id': attempt_id, 'reason': 'remove_order'})
    return problems
