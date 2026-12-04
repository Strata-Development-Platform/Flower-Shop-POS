"""Read-only batch reconciliation; never change balances or assume bank funding."""
import re
from decimal import Decimal,InvalidOperation

def cents(value):
    if not isinstance(value,str) or not re.fullmatch(r"-?[0-9]{1,12}(?:\.[0-9]{1,2})?",value):
        raise ValueError("Invalid settlement amount.")
    try:
        return int(Decimal(value)*100)
    except InvalidOperation:
        raise ValueError("Invalid settlement amount.") from None

def report(db,gateway,environment,batch_id):
    if environment not in ("uat","production"):
        raise ValueError("Choose a payment environment.")
    batches=gateway.settlement_batch(batch_id)
    if not isinstance(batches,list):
        raise ValueError("Unexpected processor batch format.")
    seen=set()
    rows=[]
    for batch in batches:
        if (not isinstance(batch,dict) or batch.get("merchid")!=gateway.merchant_id
                or str(batch.get("batchid"))!=batch_id or not isinstance(batch.get("txns"),list)):
            raise ValueError("Settlement batch identity could not be verified.")
        for txn in batch["txns"]:
            if not isinstance(txn,dict):
                raise ValueError("Invalid settlement transaction.")
            ref=txn.get("retref")
            if not isinstance(ref,str) or not re.fullmatch(r"[0-9]{12}",ref) or ref in seen:
                raise ValueError("Missing or duplicate settlement reference.")
            seen.add(ref)
            amount=cents(txn.get("setlamount"))
            code=txn.get("setlstat")
            if not isinstance(code,str) or not re.fullmatch(r"[A-Z]",code):
                raise ValueError("Unknown settlement status format.")
            order=txn.get("salesdoc")
            matches=db.execute("""SELECT id,amount_cents,status,ledger_key
                FROM gateway_payment_attempts WHERE provider='cardpointe' AND merchant=?
                AND environment=? AND retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
            refunds=db.execute("""SELECT r.id,r.amount_cents,r.status,NULL
                FROM gateway_reversals r JOIN gateway_payment_attempts a ON a.id=r.attempt_id
                WHERE a.provider='cardpointe' AND a.merchant=? AND a.environment=?
                AND r.kind='refund' AND r.retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
            expected=[(x[0],x[1],x[2],x[3],"sale") for x in matches]
            expected += [(x[0],-x[1],x[2],x[3],"refund") for x in refunds]
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_refund_intents'").fetchone():
                native=db.execute("""SELECT r.id,r.amount_cents,r.status,r.refund_id
                    FROM gateway_refund_intents r JOIN gateway_payment_attempts a ON a.id=r.attempt_id
                    WHERE a.provider='cardpointe' AND a.merchant=? AND a.environment=?
                    AND r.kind='refund' AND r.retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
                expected += [(x[0],-x[1],x[2],f"checkout_refunds:{x[3]}" if x[3] else None,"refund") for x in native]
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_collection_refund_intents'").fetchone():
                collections=db.execute("""SELECT r.id,r.amount_cents,r.status,r.adjustment_id
                    FROM gateway_collection_refund_intents r JOIN gateway_payment_attempts a ON a.id=r.attempt_id
                    WHERE a.provider='cardpointe' AND a.merchant=? AND a.environment=?
                    AND r.kind='refund' AND r.retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
                expected += [(x[0],-x[1],x[2],f"invoice_adjustments:{x[3]}" if x[3] else None,"refund") for x in collections]
            result={"retref":ref,"amount_cents":amount,"processor_status":code,"local_id":None,
                    "expected_cents":None,"local_status":None,"ledger_key":None,"kind":None,"match":"unmatched"}
            if len(expected)>1:
                result["match"]="ambiguous"
            elif expected:
                local_id,expected_amount,local_status,ledger_key,kind=expected[0]
                result.update(local_id=local_id,expected_cents=expected_amount,local_status=local_status,
                              ledger_key=ledger_key,kind=kind)
                if order!=local_id:
                    result["match"]="identity_mismatch"
                elif amount!=expected_amount:
                    result["match"]="amount_mismatch"
                elif code!="Y":
                    result["match"]="processor_review"
                elif local_status not in (("approved","posted") if kind=="sale" else ("verified","posted")):
                    result["match"]="local_review"
                elif environment=="production" and (not ledger_key or local_status!="posted"):
                    result["match"]="ledger_review"
                else:
                    result["match"]="matched"
            rows.append(result)
    return {"environment":environment,"batch_id":batch_id,"merchant":gateway.merchant_id,
            "transaction_count":len(rows),"net_cents":sum(row["amount_cents"] for row in rows),
            "matched_count":sum(row["match"]=="matched" for row in rows),
            "review_count":sum(row["match"]!="matched" for row in rows),
            "rows":rows,"bank_funding_verified":False,"ledger_changed":False}
