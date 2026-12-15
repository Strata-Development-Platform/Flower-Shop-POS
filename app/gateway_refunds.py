"""Internal production checkout refunds. No public route or activation.

Reserve before external I/O; never repeat a sending or uncertain reversal.
Partial refunds require settlement. A void always reverses the entire charge.
"""
import re
import uuid
from decimal import Decimal
if __package__:
    from . import gateway_attempts as attempts, gateway_reversals as reversals, order_refunds
    from .cardpointe import GatewayUncertain
    from .cardpointe_execution import amount_matches, reference
else:
    import gateway_attempts as attempts, gateway_reversals as reversals, order_refunds
    from cardpointe import GatewayUncertain
    from cardpointe_execution import amount_matches, reference

SCHEMA="""CREATE TABLE IF NOT EXISTS gateway_refund_intents (
    id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
    attempt_id TEXT NOT NULL REFERENCES gateway_payment_attempts(id),
    payment_id INTEGER NOT NULL REFERENCES payments(id),
    entity_id INTEGER NOT NULL, actor INTEGER NOT NULL, location_id INTEGER NOT NULL,
    register_id INTEGER NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
    reason TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('void','refund')),
    status TEXT NOT NULL CHECK(status IN ('sending','uncertain','review','verified','posted')),
    retrieval_ref TEXT, refund_id INTEGER UNIQUE REFERENCES checkout_refunds(id),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CHECK((status='posted')=(refund_id IS NOT NULL))
)"""

class SettlementRequired(ValueError):
    """The original payment cannot be partially reversed before settlement."""

def get(db,key):
    cur=db.execute("SELECT * FROM gateway_refund_intents WHERE request_key=?",(key,))
    row=cur.fetchone()
    return dict(zip((c[0] for c in cur.description),row)) if row else None

def original(db,gateway,attempt_id,payment_id,*,environment='production'):
    row=attempts.get(db,attempt_id)
    if (row["provider"],row["environment"],row["merchant"],row["status"],row["ledger_key"])!=(
            "cardpointe",environment,gateway.merchant_id,"posted",f"payments:{payment_id}"):
        raise ValueError("Only a matching posted checkout payment may be refunded here.")
    if (environment not in ('uat','production') or
            not re.fullmatch(r"https://[A-Za-z0-9-]+\.cardconnect\.com/cardconnect/rest/",gateway.base) or
            gateway.base.split(".cardconnect.com/",1)[0].lower().endswith("-uat") != (environment=='uat')):
        raise ValueError("Gateway endpoint and payment environment must match.")
    return row

def operation(evidence,row,amount,already_reserved):
    if not reversals.original_matches(evidence,row) or evidence.get("respstat")!="A" or evidence.get("timeoutresp"):
        raise ValueError("Original processor payment could not be verified.")
    if not amount_matches(evidence.get("amount"),row["amount_cents"]):
        raise ValueError("Original processor amount differs.")
    if evidence.get("setlstat") in ("Authorized","Queued for Capture") and evidence.get("voidable")=="Y":
        if amount!=row["amount_cents"] or already_reserved:
            raise SettlementRequired("Wait for settlement before issuing a partial refund.")
        return "void"
    if evidence.get("setlstat")=="Accepted" and evidence.get("refundable")=="Y":
        return "refund"
    raise ValueError("Processor does not confirm that the payment can be reversed.")

def validate_local(db,user,eid,payment_id,amount):
    if not order_refunds.can_approve(user) or not user.register or not user.location:
        raise ValueError("Refund permission and collecting register required.")
    if not db.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active",(user.register,user.location)).fetchone():
        raise ValueError("Select an active collecting register.")
    available=next((r for r in order_refunds.refundable(db,eid,user.location) if r["id"]==payment_id),None)
    if not available or available["method"]!="credit_card" or amount>available["remaining_cents"]:
        raise ValueError("Refund exceeds the native refundable card payment.")
    return available

def reserve(db,gateway,attempt_id,user,*,key,eid,payment_id,amount,reason,environment='production'):
    order_refunds.validate_request(key,payment_id,amount,reason)
    if not order_refunds.can_approve(user):
        raise ValueError("Refund approval required.")
    row=original(db,gateway,attempt_id,payment_id,environment=environment)
    identity=(attempt_id,payment_id,eid,user.id,user.location,user.register,amount,reason.strip())
    def existing():
        prior=get(db,key)
        if prior and tuple(prior[k] for k in ("attempt_id","payment_id","entity_id","actor","location_id","register_id","amount_cents","reason"))!=identity:
            raise ValueError("Refund reference already belongs to another request.")
        return prior
    if prior:=existing():
        return prior,False
    evidence=gateway.inquire(row["retrieval_ref"])
    with attempts.transaction(db):
        if prior:=existing():
            return prior,False
        available=validate_local(db,user,eid,payment_id,amount)
        if db.execute("SELECT 1 FROM checkout_refunds WHERE request_key=?",(key,)).fetchone():
            raise ValueError("Refund reference is already recorded.")
        # Unposted intents still reserve money. Posted intents are reflected in native balance.
        pending=db.execute("SELECT coalesce(sum(amount_cents),0) FROM gateway_refund_intents WHERE attempt_id=? AND status!='posted'",(attempt_id,)).fetchone()[0]
        total=db.execute("SELECT coalesce(sum(amount_cents),0) FROM gateway_refund_intents WHERE attempt_id=?",(attempt_id,)).fetchone()[0]
        if amount+pending>available["remaining_cents"] or amount+total>row["amount_cents"]:
            raise ValueError("Existing refunds reserve the remaining processor payment.")
        if pending:
            raise ValueError("Reconcile the existing refund before submitting another.")
        kind=operation(evidence,row,amount,total)
        stamp=attempts.now()
        db.execute("""INSERT INTO gateway_refund_intents
            (id,request_key,attempt_id,payment_id,entity_id,actor,location_id,register_id,amount_cents,reason,kind,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'sending',?,?)""",
            (uuid.uuid4().hex,key,*identity,kind,stamp,stamp))
        return get(db,key),True

def outcome(db,intent,status,ref=None):
    with attempts.transaction(db):
        if get(db,intent["request_key"])!=intent:
            raise ValueError("Refund changed during verification.")
        db.execute("UPDATE gateway_refund_intents SET status=?,retrieval_ref=COALESCE(?,retrieval_ref),updated_at=? WHERE id=?",
            (status,ref,attempts.now(),intent["id"]))
        return get(db,intent["request_key"])

def send(db,gateway,attempt_id,user,*,environment='production',**request):
    intent,claimed=reserve(db,gateway,attempt_id,user,environment=environment,**request)
    if not claimed:
        return intent
    row=original(db,gateway,attempt_id,intent["payment_id"],environment=environment)
    ref=None
    try:
        if intent["kind"]=="void":
            gateway.void(row["retrieval_ref"])
        else:
            response=gateway.refund(row["retrieval_ref"],intent["amount_cents"],order_id=intent["id"])
            if isinstance(response,dict) and response.get("merchid")==row["merchant"]:
                ref=reference(response)
        if ref:
            intent=outcome(db,intent,"sending",ref)
        verified=reversals.verify(gateway,row,intent)
        return outcome(db,intent,"verified" if verified else "review",verified)
    except GatewayUncertain:
        return outcome(db,intent,"uncertain",ref)

def reconcile(db,gateway,key,user,*,environment='production'):
    intent=get(db,key)
    if not intent or not order_refunds.can_approve(user) or intent["actor"]!=user.id or intent["status"] not in ("uncertain","review"):
        raise ValueError("No recoverable refund for this operator.")
    row=original(db,gateway,intent["attempt_id"],intent["payment_id"],environment=environment)
    try:
        ref=reversals.verify(gateway,row,intent)
    except GatewayUncertain:
        return intent
    return outcome(db,intent,"verified",ref) if ref else intent

def post(pos,db,key,user,*,environment='production'):
    """Post verified external refund into the native ledger, exactly once."""
    if environment not in ('uat','production'):
        raise ValueError("Payments for this environment are disabled.")
    with attempts.transaction(db):
        intent=get(db,key)
        if not intent or not order_refunds.can_approve(user) or (intent["actor"],intent["location_id"],intent["register_id"])!=(user.id,user.location,user.register):
            raise ValueError("Refund belongs to a different approved operator or register.")
        enabled=getattr(pos,'cardpointe_sandbox_ledger_enabled' if environment=='uat'
                        else 'cardpointe_production_enabled',lambda:False)()
        scope_table=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_pos_checkouts'").fetchone()
        scoped=scope_table and db.execute('''SELECT 1 FROM cardpointe_pos_checkouts p
            JOIN gateway_payment_attempts g ON g.checkout_key=p.checkout_key WHERE g.id=?''',(intent['attempt_id'],)).fetchone()
        if scoped:
            enabled=getattr(pos,'cardpointe_pos_attempt_allowed',lambda *args,**kwargs:False)(
                db,intent['attempt_id'],environment=environment)
        elif not enabled and environment=='production':
            enabled=(getattr(pos,'cardpointe_storefront_attempt_allowed',lambda *args,**kwargs:False)(
                db,intent['attempt_id']) or getattr(pos,'cardpointe_pos_attempt_allowed',lambda *args,**kwargs:False)(
                db,intent['attempt_id']))
        if not enabled:
            raise ValueError("Payments for this environment are disabled.")
        if intent["status"]=="posted":
            return intent
        if intent["status"]!="verified" or not intent["retrieval_ref"]:
            raise ValueError("Verified processor reversal required.")
        row=attempts.get(db,intent["attempt_id"])
        if (row["provider"],row["environment"],row["status"],row["ledger_key"])!=("cardpointe",environment,"posted",f"payments:{intent['payment_id']}"):
            raise ValueError("Original processor payment is no longer linked.")
        validate_local(db,user,intent["entity_id"],intent["payment_id"],intent["amount_cents"])
        if db.execute("SELECT 1 FROM checkout_refunds WHERE request_key=?",(key,)).fetchone():
            raise ValueError("Native refund reference already exists.")
        refund_id=db.execute("""INSERT INTO checkout_refunds
            (request_key,payment_id,location_id,register_id,staff_id,cents,reason,posted_at)
            VALUES(?,?,?,?,?,?,?,?)""",(key,intent["payment_id"],user.location,user.register,user.id,
                intent["amount_cents"],intent["reason"],pos.now_iso())).lastrowid
        db.execute("UPDATE orders SET total_refunded=(coalesce(round(total_refunded*100),0)+?)/100.0 WHERE entity_id=?",
            (intent["amount_cents"],intent["entity_id"]))
        pos.audit(db,"orders",intent["entity_id"],"gateway_checkout_refund",None,
            f"Refund {refund_id}; processor reference {intent['retrieval_ref']}")
        pos.save_version(db,intent["entity_id"],f"staff:{user.id}:{user.username}","gateway_checkout_refund")
        db.execute("UPDATE gateway_refund_intents SET status='posted',refund_id=?,updated_at=? WHERE id=?",
            (refund_id,attempts.now(),intent["id"]))
        return get(db,key)


def recover_interrupted_sender(db,key):
    """Caller holds the same gateway lock as all refund senders."""
    with attempts.transaction(db):
        intent=get(db,key)
        if not intent:
            raise ValueError("Refund reference not found.")
        if intent["status"]=="sending":
            db.execute("UPDATE gateway_refund_intents SET status='uncertain',updated_at=? WHERE id=?",
                (attempts.now(),intent["id"]))
        return get(db,key)
