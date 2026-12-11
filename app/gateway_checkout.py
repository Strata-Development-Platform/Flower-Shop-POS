"""Internal checkout linkage. No public charging endpoint or activation."""
import hashlib
import json
from decimal import Decimal, InvalidOperation

if __package__:
    from . import gateway_attempts, clover_cloud
else:
    import gateway_attempts, clover_cloud

def context_digest(body, *, staff_id, location_id, register_id, amount_cents):
    # The caller must pass a normalized server-validated checkout, without credentials.
    return hashlib.sha256(json.dumps({
        "body": body, "staff_id": staff_id, "location_id": location_id,
        "register_id": register_id, "amount_cents": amount_cents,
    }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def validate_approved(db, attempt_id, *, checkout_key, actor, context_hash, amount_cents, environment='production'):
    if not isinstance(attempt_id, str) or len(attempt_id) != 32:
        raise ValueError("Invalid approved payment reference.")
    row = gateway_attempts.get(db, attempt_id)
    if (environment not in ('uat','production') or row["provider"] != "cardpointe" or row["environment"] != environment or row["status"] != "approved"
            or row["checkout_key"] != checkout_key or row["actor"] != actor
            or row["context_hash"] != context_hash or row["amount_cents"] != amount_cents):
        raise ValueError("Approved gateway payment does not match this checkout.")
    return row

def bind_payment(db, attempt_id, *, payment_id, entity_id, context_hash,
                 checkout_key, actor, location_id, register_id, amount_cents, environment='production'):
    """Bind an approved attempt to the native checkout payment within its transaction."""
    if not db.in_transaction:
        raise ValueError("Payment linkage requires an active transaction.")
    attempt = gateway_attempts.get(db, attempt_id)
    if (attempt["checkout_key"], attempt["actor"], attempt["context_hash"], attempt["amount_cents"]) != (
            checkout_key, actor, context_hash, amount_cents):
        raise ValueError("Approved payment does not match this checkout.")
    if environment not in ('uat','production') or attempt["environment"] != environment or attempt["provider"] != 'cardpointe':
        raise ValueError("Gateway payment environment does not match checkout.")
    expected_key = f"payments:{payment_id}"
    if attempt["status"] == "posted":
        if attempt["ledger_key"] != expected_key:
            raise ValueError("Payment has already been applied elsewhere.")
        return attempt
    def link(con, row):
        payment = con.execute("""SELECT entity_id,method,amount,collection_location_id,register_id
            FROM payments WHERE id=?""", (payment_id,)).fetchone()
        if not payment:
            raise ValueError("Native payment row is missing.")
        try:
            matches = Decimal(str(payment[2])) * 100 == amount_cents
        except InvalidOperation:
            matches = False
        if (payment[0] != entity_id or payment[1] != "credit_card" or not matches
                or payment[3] != location_id or payment[4] != register_id):
            raise ValueError("Native payment row does not match approved payment.")
        return expected_key
    return gateway_attempts.post_in_transaction(db, attempt_id, ledger_writer=link)

def linked_payment(db, payment_id):
    if clover_cloud.installed(db) and db.execute(
            "SELECT 1 FROM clover_sales WHERE payment_id=?", (payment_id,)).fetchone():
        return True
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_payment_attempts'").fetchone():
        return False
    if db.execute("SELECT 1 FROM gateway_payment_attempts WHERE ledger_key=?",
                  (f"payments:{payment_id}",)).fetchone():
        return True
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoice_collections'").fetchone():
        return False
    return bool(db.execute("""SELECT 1 FROM invoice_collections c JOIN gateway_payment_attempts g
        ON g.ledger_key='account:' || c.account_request_key WHERE c.payment_id=?""",(payment_id,)).fetchone())

def linked_order(db, entity_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_payment_attempts'").fetchone():
        return False
    return any(linked_payment(db,row[0]) for row in db.execute(
        "SELECT id FROM payments WHERE entity_id=?",(entity_id,)))

def sandbox_order_fully_refunded(db, entity_id):
    """Allow removal only when every linked sandbox charge has a posted native refund."""
    payments = [r[0] for r in db.execute('SELECT id FROM payments WHERE entity_id=?', (entity_id,))]
    linked = []
    for payment_id in payments:
        if not linked_payment(db, payment_id):
            continue
        rows = db.execute("""SELECT id,environment,status,amount_cents FROM gateway_payment_attempts
            WHERE provider='cardpointe' AND ledger_key=?""", (f'payments:{payment_id}',)).fetchall()
        if not rows:
            collection=db.execute('''SELECT g.id,g.environment,g.status,g.amount_cents,c.id,c.entity_id,
                    c.cents+c.fee_cents+c.fee_tax_cents,c.account_request_key
                FROM invoice_collections c JOIN gateway_payment_attempts g ON g.ledger_key='account:' || c.account_request_key
                JOIN cardpointe_test_account_orders t ON t.entity_id=c.entity_id
                JOIN orders o ON o.entity_id=t.entity_id AND o.customer_id=t.customer_id
                WHERE c.payment_id=? AND g.provider='cardpointe' ''',(payment_id,)).fetchall()
            if len(collection)!=1:
                return False
            aid,env,status,amount,cid,eid,allocated,key=collection[0]
            count=db.execute('SELECT count(*) FROM invoice_collections WHERE account_request_key=?',(key,)).fetchone()[0]
            if env!='uat' or status!='posted' or eid!=entity_id or count!=1 or allocated!=amount:
                return False
            if db.execute("SELECT 1 FROM gateway_collection_refund_intents WHERE attempt_id=? AND status!='posted'",(aid,)).fetchone():
                return False
            refunded=db.execute('''SELECT COALESCE(SUM(g.amount_cents),0) FROM gateway_collection_refund_intents g
                JOIN invoice_adjustments r ON r.id=g.adjustment_id AND r.collection_id=g.collection_id
                AND r.entity_id=g.entity_id AND r.kind='refund' AND r.cents=g.principal_cents
                AND r.fee_cents=g.fee_cents AND r.fee_tax_cents=g.tax_cents
                WHERE g.attempt_id=? AND g.collection_id=? AND g.status='posted' ''',(aid,cid)).fetchone()[0]
            if refunded!=amount:
                return False
            linked.append(aid)
            continue
        # Non-CardPointe or ambiguous links are never eligible for this exception.
        if len(rows) != 1:
            return False
        attempt_id, env, status, amount = rows[0]
        if env != 'uat' or status != 'posted':
            return False
        if db.execute("SELECT 1 FROM gateway_refund_intents WHERE attempt_id=? AND status!='posted' LIMIT 1", (attempt_id,)).fetchone():
            return False
        total = db.execute("""SELECT COALESCE(SUM(g.amount_cents),0) FROM gateway_refund_intents g
            JOIN checkout_refunds r ON r.id=g.refund_id AND r.payment_id=g.payment_id AND r.cents=g.amount_cents
            WHERE g.attempt_id=? AND g.payment_id=? AND g.status='posted'""", (attempt_id,payment_id)).fetchone()[0]
        if total != amount:
            return False
        linked.append(attempt_id)
    return bool(linked)

def collection_digest(customer_id,key,user,quote_hash):
    return hashlib.sha256(json.dumps(["account-collection",customer_id,key,user.id,user.location,
        user.register,quote_hash],separators=(",",":")).encode()).hexdigest()

def bind_collection(db,attempt_id,*,key,user,customer_id,quote,environment='production'):
    """Bind one processor payment to all native invoice allocations atomically."""
    if not db.in_transaction:
        raise ValueError("Collection linkage requires a transaction.")
    digest=collection_digest(customer_id,key,user,quote["quote_hash"])
    validate_approved(db,attempt_id,checkout_key=key,actor=str(user.id),
        context_hash=digest,amount_cents=quote["total_cents"],environment=environment)
    if quote["store_credit_cents"] or not quote["allocations"]:
        raise ValueError("Integrated collections currently exclude overpayments.")
    def link(con,row):
        actual=con.execute("""SELECT c.entity_id,c.cents,c.fee_cents,c.fee_tax_cents,c.method,
                c.location_id,c.register_id,c.staff_id,p.amount,p.method,p.entity_id,
                p.collection_location_id,p.register_id
            FROM invoice_collections c JOIN payments p ON p.id=c.payment_id
            WHERE c.account_request_key=? ORDER BY c.entity_id""",(key,)).fetchall()
        expected=sorted((a["entity_id"],a["cents"],a["fee_cents"],a["fee_tax_cents"]) for a in quote["allocations"])
        if [tuple(r[:4]) for r in actual]!=expected:
            raise ValueError("Native invoice allocations differ from the approved quote.")
        if sum(r[1]+r[2]+r[3] for r in actual)!=row["amount_cents"]:
            raise ValueError("Collection total differs from the approved payment.")
        for r in actual:
            if (tuple(r[4:8])!=("credit_card",user.location,user.register,user.id)
                    or Decimal(str(r[8]))*100!=r[1] or tuple(r[9:])!=("credit_card",r[0],user.location,user.register)):
                raise ValueError("Native collection tender differs from the approved payment.")
        return "account:"+key
    return gateway_attempts.post_in_transaction(db,attempt_id,ledger_writer=link)
