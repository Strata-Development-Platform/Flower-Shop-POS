"""Verified production refund of one native house-account allocation.
All refund intents for the original card payment share a processor amount cap.
Caller must hold the gateway credential lock for send/recovery/post.
"""
import uuid
import re
import json
import hashlib
import hmac
if __package__:
    from . import gateway_attempts as attempts, gateway_refunds as refunds, gateway_reversals as reversals, order_refunds, cardpointe_test_accounts
    from .cardpointe import GatewayUncertain
    from .cardpointe_execution import reference
else:
    import gateway_attempts as attempts, gateway_refunds as refunds, gateway_reversals as reversals, order_refunds, cardpointe_test_accounts
    from cardpointe import GatewayUncertain
    from cardpointe_execution import reference

SCHEMA="""CREATE TABLE IF NOT EXISTS gateway_collection_refund_intents (
    id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
    attempt_id TEXT NOT NULL REFERENCES gateway_payment_attempts(id),
    collection_id INTEGER NOT NULL REFERENCES invoice_collections(id),
    entity_id INTEGER NOT NULL, actor INTEGER NOT NULL, location_id INTEGER NOT NULL, register_id INTEGER NOT NULL,
    principal_cents INTEGER NOT NULL CHECK(principal_cents>0),
    fee_cents INTEGER NOT NULL CHECK(fee_cents>=0), tax_cents INTEGER NOT NULL CHECK(tax_cents>=0),
    amount_cents INTEGER NOT NULL CHECK(amount_cents=principal_cents+fee_cents+tax_cents),
    reason TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('void','refund')),
    status TEXT NOT NULL CHECK(status IN ('sending','uncertain','review','verified','posted')),
    retrieval_ref TEXT, adjustment_id INTEGER UNIQUE REFERENCES invoice_adjustments(id),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CHECK((status='posted')=(adjustment_id IS NOT NULL))
)"""

BATCH_SCHEMA="""CREATE TABLE IF NOT EXISTS gateway_collection_void_batches (
    id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
    attempt_id TEXT NOT NULL UNIQUE REFERENCES gateway_payment_attempts(id),
    collection_id INTEGER NOT NULL, actor INTEGER NOT NULL, location_id INTEGER NOT NULL, register_id INTEGER NOT NULL,
    amount_cents INTEGER NOT NULL, reason TEXT NOT NULL, allocations TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('sending','uncertain','review','verified','posted')),
    retrieval_ref TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
)"""

def get(db,key):
    cur=db.execute("SELECT * FROM gateway_collection_refund_intents WHERE request_key=?",(key,))
    row=cur.fetchone()
    return dict(zip((c[0] for c in cur.description),row)) if row else None

def original(db,gateway,collection_id,*,environment='production'):
    row=db.execute("""SELECT g.id FROM invoice_collections c JOIN gateway_payment_attempts g
        ON g.ledger_key='account:' || c.account_request_key
        WHERE c.id=? AND g.provider='cardpointe' AND g.environment=?
        AND g.status='posted' AND g.merchant=? AND c.method='credit_card'""",(collection_id,environment,gateway.merchant_id)).fetchone()
    if not row:
        raise ValueError("Collection is not linked to this gateway merchant and environment.")
    if (environment not in ('uat','production') or not re.fullmatch(r"https://[A-Za-z0-9-]+\.cardconnect\.com/cardconnect/rest/",gateway.base)
            or gateway.base.split(".cardconnect.com/",1)[0].lower().endswith("-uat") != (environment=='uat')):
        raise ValueError("Gateway endpoint and payment environment must match.")
    if environment=='uat':
        test=db.execute('''SELECT o.customer_id,o.entity_id FROM invoice_collections c
            JOIN orders o ON o.entity_id=c.entity_id WHERE c.id=?''',(collection_id,)).fetchone()
        if not test:
            raise ValueError('Sandbox test invoice unavailable.')
        cardpointe_test_accounts.validate_allocations(db,test[0],[{'entity_id':test[1]}])
    return attempts.get(db,row[0])

def allocation(db,user,eid,collection_id,principal):
    if not order_refunds.can_approve(user) or not db.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active",
                                       (user.register,user.location)).fetchone():
        raise ValueError("Refund permission and active collecting register required.")
    payment=next((r for r in order_refunds.refundable_collections(db,eid,user.location)
                  if r["id"]==collection_id and r["method"]=="credit_card"),None)
    if not payment:
        raise ValueError("No refundable allocation at this location.")
    fee,tax=order_refunds.collection_fees(payment,principal,payment["cents"]-payment["remaining_cents"],
        payment["refunded_fee_cents"],payment["refunded_tax_cents"])
    if fee<0 or tax<0:
        raise ValueError("Previous fee or tax reversal requires review.")
    return fee,tax

def batch_review_hash(plan):
    payload=[plan['attempt_id'],plan['amount_cents'],plan['allocations']]
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def plan_full_void(db,gateway,user,collection_id,*,evidence=None):
    """Review a complete account-payment void without writing or sending it.

    The caller must hold the gateway lock and revalidate this plan atomically
    before any future processor operation. This function does not reserve funds.
    """
    row=original(db,gateway,collection_id)
    if not user.admin or not db.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active",
                                       (user.register,user.location)).fetchone():
        raise ValueError("Administrator and active collecting register required.")
    if db.execute("SELECT 1 FROM gateway_collection_refund_intents WHERE attempt_id=?",(row["id"],)).fetchone():
        raise ValueError("Existing refund evidence requires review.")
    if db.execute("SELECT 1 FROM gateway_collection_void_batches WHERE attempt_id=?",(row["id"],)).fetchone():
        raise ValueError("Existing full void evidence requires review.")
    key=row["ledger_key"][len("account:"):]
    collections=db.execute("""SELECT id,entity_id,location_id,method,cents,fee_cents,fee_tax_cents
        FROM invoice_collections WHERE account_request_key=? ORDER BY id""",(key,)).fetchall()
    if not collections:
        raise ValueError("Original invoice allocations are missing.")
    items=[]
    for collection in collections:
        cid,eid,location,method,principal,fee,tax=collection
        if location!=user.location or method!="credit_card" or principal<=0:
            raise ValueError("Invoice allocations require review at their original location.")
        if db.execute("SELECT 1 FROM invoice_adjustments WHERE collection_id=? AND kind='refund'",(cid,)).fetchone():
            raise ValueError("A previously refunded allocation requires review.")
        actual_fee,actual_tax=allocation(db,user,eid,cid,principal)
        if (actual_fee,actual_tax)!=(fee,tax):
            raise ValueError("Invoice fee allocation changed.")
        items.append({"collection_id":cid,"entity_id":eid,"principal_cents":principal,
                      "fee_cents":fee,"tax_cents":tax,"amount_cents":principal+fee+tax})
    if sum(item["amount_cents"] for item in items)!=row["amount_cents"]:
        raise ValueError("Invoice allocations do not equal the processor payment.")
    if evidence is None:
        evidence=gateway.inquire(row["retrieval_ref"])
    if refunds.operation(evidence,row,row["amount_cents"],0)!="void":
        raise ValueError("The processor payment is not eligible for a full pre-settlement void.")
    result={"attempt_id":row["id"],"amount_cents":row["amount_cents"],"allocations":items}
    return {**result,"review_hash":batch_review_hash(result)}

def batch_get(db,key):
    cursor=db.execute("SELECT * FROM gateway_collection_void_batches WHERE request_key=?",(key,))
    row=cursor.fetchone()
    return dict(zip((col[0] for col in cursor.description),row)) if row else None

def reserve_batch(db,gateway,user,*,key,collection_id,expected,reason,review_hash):
    order_refunds.validate_request(key,collection_id,expected,reason)
    if not isinstance(review_hash,str) or not re.fullmatch(r'[a-f0-9]{64}',review_hash):
        raise ValueError('Review the full void allocations first.')
    original_row=original(db,gateway,collection_id)
    identity=(original_row['id'],collection_id,user.id,user.location,user.register,expected,reason.strip())
    def existing():
        prior=batch_get(db,key)
        if prior and tuple(prior[k] for k in ('attempt_id','collection_id','actor','location_id','register_id','amount_cents','reason'))!=identity:
            raise ValueError('Void reference belongs to another request.')
        if prior and not hmac.compare_digest(review_hash,batch_review_hash({'attempt_id':prior['attempt_id'],
                'amount_cents':prior['amount_cents'],'allocations':json.loads(prior['allocations'])})):
            raise ValueError('Void reference belongs to a different reviewed allocation.')
        return prior
    if not user.admin:
        raise ValueError('Administrator approval required.')
    if prior:=existing(): return prior,False
    evidence=gateway.inquire(original_row['retrieval_ref'])
    with attempts.transaction(db):
        if prior:=existing(): return prior,False
        if db.execute('SELECT 1 FROM gateway_collection_void_batches WHERE attempt_id=?',(original_row['id'],)).fetchone():
            raise ValueError('A void for this payment already exists.')
        plan=plan_full_void(db,gateway,user,collection_id,evidence=evidence)
        if plan['amount_cents']!=expected or not hmac.compare_digest(plan['review_hash'],review_hash):
            raise ValueError('Review the updated invoice allocations before voiding.')
        stamp=attempts.now()
        db.execute('''INSERT INTO gateway_collection_void_batches
            (id,request_key,attempt_id,collection_id,actor,location_id,register_id,amount_cents,reason,allocations,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,'sending',?,?)''',
            (uuid.uuid4().hex,key,*identity,json.dumps(plan['allocations'],sort_keys=True,separators=(',',':')),stamp,stamp))
        return batch_get(db,key),True

def batch_outcome(db,intent,status,ref=None):
    with attempts.transaction(db):
        if batch_get(db,intent['request_key'])!=intent:
            raise ValueError('Void changed during verification.')
        db.execute('UPDATE gateway_collection_void_batches SET status=?,retrieval_ref=COALESCE(?,retrieval_ref),updated_at=? WHERE id=?',
                   (status,ref,attempts.now(),intent['id']))
        return batch_get(db,intent['request_key'])

def send_batch(db,gateway,user,**request):
    intent,claimed=reserve_batch(db,gateway,user,**request)
    if not claimed: return intent
    row=original(db,gateway,intent['collection_id'])
    try:
        gateway.void(row['retrieval_ref'])
        verified=reversals.verify(gateway,row,{'kind':'void','amount_cents':intent['amount_cents'],'id':intent['id']})
        return batch_outcome(db,intent,'verified' if verified else 'review',verified)
    except GatewayUncertain:
        return batch_outcome(db,intent,'uncertain')

def reconcile_batch(db,gateway,key,user):
    intent=batch_get(db,key)
    if not intent or not user.admin or (intent['actor'],intent['location_id'],intent['register_id'])!=(user.id,user.location,user.register):
        raise ValueError('Void belongs to another operator or register.')
    if intent['status']=='sending': intent=batch_outcome(db,intent,'uncertain')
    if intent['status'] not in ('uncertain','review'): return intent
    row=original(db,gateway,intent['collection_id'])
    try:
        ref=reversals.verify(gateway,row,{'kind':'void','amount_cents':intent['amount_cents'],'id':intent['id']})
    except GatewayUncertain:
        return intent
    return batch_outcome(db,intent,'verified',ref) if ref else intent

def post_batch(pos,db,key,user):
    if not getattr(pos,'cardpointe_production_enabled',lambda:False)():
        raise ValueError('Production refunds are disabled.')
    with attempts.transaction(db):
        intent=batch_get(db,key)
        if not intent or not user.admin or (intent['actor'],intent['location_id'],intent['register_id'])!=(user.id,user.location,user.register):
            raise ValueError('Void belongs to another operator or register.')
        if intent['status']=='posted': return intent
        if intent['status']!='verified' or not intent['retrieval_ref']:
            raise ValueError('Verified processor void required.')
        row=attempts.get(db,intent['attempt_id'])
        if (row['environment'],row['provider'],row['status'])!=('production','cardpointe','posted'):
            raise ValueError('Original payment linkage changed.')
        items=json.loads(intent['allocations'])
        if (not isinstance(items,list) or not items or row['amount_cents']!=intent['amount_cents']
                or any(item['amount_cents']!=item['principal_cents']+item['fee_cents']+item['tax_cents'] for item in items)
                or len({item['collection_id'] for item in items})!=len(items)
                or sum(item['amount_cents'] for item in items)!=row['amount_cents']):
            raise ValueError('Void allocation evidence changed.')
        if not isinstance(row['ledger_key'],str) or not row['ledger_key'].startswith('account:'):
            raise ValueError('Original account payment linkage changed.')
        actual=db.execute('SELECT id,entity_id,cents,fee_cents,fee_tax_cents FROM invoice_collections WHERE account_request_key=? ORDER BY id',
                          (row['ledger_key'][8:],)).fetchall()
        expected=[(item['collection_id'],item['entity_id'],item['principal_cents'],item['fee_cents'],item['tax_cents']) for item in items]
        if [tuple(r) for r in actual]!=expected:
            raise ValueError('Original invoice allocations changed; reconcile before posting.')
        for item in items:
            linked=db.execute('SELECT account_request_key FROM invoice_collections WHERE id=? AND entity_id=?',
                              (item['collection_id'],item['entity_id'])).fetchone()
            if not linked or row['ledger_key']!='account:'+str(linked[0]):
                raise ValueError('Invoice allocation linkage changed.')
            if db.execute("SELECT 1 FROM invoice_adjustments WHERE collection_id=? AND kind='refund'",(item['collection_id'],)).fetchone():
                raise ValueError('Invoice has already been refunded; reconcile before posting.')
            fee,tax=allocation(db,user,item['entity_id'],item['collection_id'],item['principal_cents'])
            if (fee,tax)!=(item['fee_cents'],item['tax_cents']):
                raise ValueError('Invoice fee or tax changed; reconcile before posting.')
            adjustment=db.execute('''INSERT INTO invoice_adjustments
                (request_key,entity_id,collection_id,location_id,register_id,staff_id,kind,cents,reason,posted_at,fee_cents,fee_tax_cents)
                VALUES(?,?,?,?,?,?,'refund',?,?,?,?,?)''',
                (intent['id']+':'+str(item['collection_id']),item['entity_id'],item['collection_id'],user.location,
                 user.register,user.id,item['principal_cents'],intent['reason'],pos.now_iso(),fee,tax)).lastrowid
            pos.audit(db,'orders',item['entity_id'],'gateway_collection_void',None,
                      f"Adjustment {adjustment}; processor reference {intent['retrieval_ref']}")
            pos.save_version(db,item['entity_id'],f'staff:{user.id}:{user.username}','gateway_collection_void')
        db.execute("UPDATE gateway_collection_void_batches SET status='posted',updated_at=? WHERE id=?",(attempts.now(),intent['id']))
        return batch_get(db,key)

def reserve(db,gateway,user,*,key,eid,collection_id,principal,expected,reason,environment='production'):
    order_refunds.validate_request(key,collection_id,principal,reason)
    if not order_refunds.can_approve(user) or type(expected) is not int:
        raise ValueError("Refund approval and reviewed total required.")
    row=original(db,gateway,collection_id,environment=environment)
    identity=(row["id"],collection_id,eid,user.id,user.location,user.register,principal,expected,reason.strip())
    def existing():
        prior=get(db,key)
        if prior and tuple(prior[k] for k in ("attempt_id","collection_id","entity_id","actor","location_id","register_id",
            "principal_cents","amount_cents","reason"))!=identity:
            raise ValueError("Refund reference belongs to another request.")
        return prior
    if prior:=existing():
        return prior,False
    evidence=gateway.inquire(row["retrieval_ref"])
    with attempts.transaction(db):
        if prior:=existing():
            return prior,False
        if db.execute("SELECT 1 FROM gateway_collection_void_batches WHERE attempt_id=?",(row["id"],)).fetchone():
            raise ValueError("An existing full void requires review.")
        fee,tax=allocation(db,user,eid,collection_id,principal)
        if principal+fee+tax!=expected:
            raise ValueError("Review the updated refund total including fee and tax.")
        if db.execute("SELECT 1 FROM invoice_adjustments WHERE request_key=?",(key,)).fetchone():
            raise ValueError("Refund reference already recorded.")
        total,pending=db.execute("""SELECT coalesce(sum(amount_cents),0),
            coalesce(sum(CASE WHEN status!='posted' THEN 1 ELSE 0 END),0)
            FROM gateway_collection_refund_intents WHERE attempt_id=?""",(row["id"],)).fetchone()
        if pending or total+expected>row["amount_cents"]:
            raise ValueError("Existing refund evidence must be reconciled or exceeds the original charge.")
        kind=refunds.operation(evidence,row,expected,total)
        stamp=attempts.now()
        db.execute("""INSERT INTO gateway_collection_refund_intents
            (id,request_key,attempt_id,collection_id,entity_id,actor,location_id,register_id,
             principal_cents,fee_cents,tax_cents,amount_cents,reason,kind,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'sending',?,?)""",
            (uuid.uuid4().hex,key,row["id"],collection_id,eid,user.id,user.location,user.register,
             principal,fee,tax,expected,reason.strip(),kind,stamp,stamp))
        return get(db,key),True

def outcome(db,intent,status,ref=None):
    with attempts.transaction(db):
        if get(db,intent["request_key"])!=intent:
            raise ValueError("Refund changed during verification.")
        db.execute("""UPDATE gateway_collection_refund_intents SET status=?,
            retrieval_ref=COALESCE(?,retrieval_ref),updated_at=? WHERE id=?""",
            (status,ref,attempts.now(),intent["id"]))
        return get(db,intent["request_key"])

def send(db,gateway,user,*,environment='production',**request):
    intent,claimed=reserve(db,gateway,user,environment=environment,**request)
    if not claimed:
        return intent
    row=original(db,gateway,intent["collection_id"],environment=environment)
    ref=None
    try:
        if intent["kind"]=="void":
            gateway.void(row["retrieval_ref"])
        else:
            result=gateway.refund(row["retrieval_ref"],intent["amount_cents"],order_id=intent["id"])
            if isinstance(result,dict) and result.get("merchid")==row["merchant"]:
                ref=reference(result)
        if ref:
            intent=outcome(db,intent,"sending",ref)
        verified=reversals.verify(gateway,row,intent)
        return outcome(db,intent,"verified" if verified else "review",verified)
    except GatewayUncertain:
        return outcome(db,intent,"uncertain",ref)

def reconcile(db,gateway,key,user,*,environment='production'):
    intent=get(db,key)
    if not intent or not order_refunds.can_approve(user) or (intent["actor"],intent["location_id"],intent["register_id"])!=(user.id,user.location,user.register):
        raise ValueError("Refund belongs to another operator or register.")
    if intent["status"]=="sending":
        intent=outcome(db,intent,"uncertain")
    if intent["status"] not in ("uncertain","review"):
        return intent
    row=original(db,gateway,intent["collection_id"],environment=environment)
    try:
        ref=reversals.verify(gateway,row,intent)
    except GatewayUncertain:
        return intent
    return outcome(db,intent,"verified",ref) if ref else intent

def post(pos,db,key,user,*,environment='production'):
    if environment not in ('uat','production') or not getattr(pos,
            'cardpointe_sandbox_account_enabled' if environment=='uat' else 'cardpointe_production_enabled',lambda:False)():
        raise ValueError('Refunds for this environment are disabled.')
    with attempts.transaction(db):
        intent=get(db,key)
        if not intent or not order_refunds.can_approve(user) or (intent["actor"],intent["location_id"],intent["register_id"])!=(user.id,user.location,user.register):
            raise ValueError("Refund belongs to another operator or register.")
        if intent["status"]=="posted":
            return intent
        if intent["status"]!="verified" or not intent["retrieval_ref"]:
            raise ValueError("Verified processor reversal required.")
        row=attempts.get(db,intent["attempt_id"])
        linked=db.execute("SELECT account_request_key FROM invoice_collections WHERE id=?",(intent["collection_id"],)).fetchone()
        if not linked or (row["environment"],row["status"],row["ledger_key"])!=(environment,"posted","account:"+str(linked[0])):
            raise ValueError("Original collection linkage changed.")
        if environment=='uat':
            test=db.execute('SELECT customer_id FROM orders WHERE entity_id=?',(intent['entity_id'],)).fetchone()
            if not test:
                raise ValueError('Sandbox test invoice unavailable.')
            cardpointe_test_accounts.validate_allocations(db,test[0],[{'entity_id':intent['entity_id']}])
        fee,tax=allocation(db,user,intent["entity_id"],intent["collection_id"],intent["principal_cents"])
        if (fee,tax)!=(intent["fee_cents"],intent["tax_cents"]):
            raise ValueError("Native fee or tax allocation changed; reconcile before posting.")
        adjustment=db.execute("""INSERT INTO invoice_adjustments
            (request_key,entity_id,collection_id,location_id,register_id,staff_id,kind,cents,reason,posted_at,fee_cents,fee_tax_cents)
            VALUES(?,?,?,?,?,?,'refund',?,?,?,?,?)""",(key,intent["entity_id"],intent["collection_id"],
                user.location,user.register,user.id,intent["principal_cents"],intent["reason"],pos.now_iso(),fee,tax)).lastrowid
        pos.audit(db,"orders",intent["entity_id"],"gateway_collection_refund",None,
                  f"Adjustment {adjustment}; processor reference {intent['retrieval_ref']}")
        pos.save_version(db,intent["entity_id"],f"staff:{user.id}:{user.username}","gateway_collection_refund")
        db.execute("UPDATE gateway_collection_refund_intents SET status='posted',adjustment_id=?,updated_at=? WHERE id=?",
                   (adjustment,attempts.now(),intent["id"]))
        return get(db,key)

