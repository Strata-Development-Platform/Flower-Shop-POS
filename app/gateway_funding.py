"""Read-only, redacted processor funding summaries and transaction comparison."""
import re
from datetime import date
if __package__:
    from .gateway_settlement import cents
else:
    from gateway_settlement import cents

FUNDING_FIELDS=("netsales","thirdparty","adjustment","interchangefee","servicecharge",
                "fee","reversal","otheradjustment","totalfunding")

def report(db,gateway,environment,funding_date,page,bank_cents=None):
    if environment not in ("uat","production") or type(page) is not int or not 1<=page<=1000:
        raise ValueError("Invalid funding environment or page.")
    if date.fromisoformat(funding_date).isoformat()!=funding_date:
        raise ValueError("Enter an ISO funding date.")
    if bank_cents is not None and (type(bank_cents) is not int or abs(bank_cents)>10**14):
        raise ValueError("Enter a valid observed bank deposit total.")
    result=gateway.funding(funding_date,page=page,limit=100)
    if not isinstance(result,dict) or result.get("merchid")!=gateway.merchant_id or result.get("fundingdate")!=funding_date:
        raise ValueError("Funding merchant or date could not be verified.")
    try:
        current=int(result["currentPageSize"])
        size=int(result["perPageSize"])
        number=int(result["pageNumber"])
    except (KeyError,TypeError,ValueError):
        raise ValueError("Funding page metadata is missing.") from None
    if number!=page or not 0<=current<=size<=100 or size==0:
        raise ValueError("Unexpected funding page metadata.")
    funding=result.get("fundings")
    txns=result.get("txns")
    if not isinstance(funding,list) or not isinstance(txns,list) or len(txns)!=current:
        raise ValueError("Incomplete funding data.")
    summaries=[]
    for row in funding:
        if not isinstance(row,dict) or row.get("currency")!="USD":
            raise ValueError("Unsupported funding currency.")
        # Never expose bank account, routing, trace, or card numbers.
        summaries.append({field+"_cents":cents(row[field]) for field in FUNDING_FIELDS})
    totals={field+"_cents":sum(r[field+"_cents"] for r in summaries) for field in FUNDING_FIELDS}
    rows=[]
    seen=set()
    for txn in txns:
        if not isinstance(txn,dict) or txn.get("currency")!="USD":
            raise ValueError("Unsupported funding transaction.")
        ref=txn.get("retref")
        if not isinstance(ref,str) or not re.fullmatch(r"[0-9]{12}",ref) or ref in seen:
            raise ValueError("Invalid or repeated funding reference.")
        seen.add(ref)
        amount=cents(txn.get("amount"))
        kind=txn.get("type")
        processor_status=txn.get("status")
        matches=[]
        if kind=="SALE":
            matches=db.execute("""SELECT id,amount_cents,status,ledger_key FROM gateway_payment_attempts
                WHERE provider='cardpointe' AND merchant=? AND environment=? AND retrieval_ref=?""",
                (gateway.merchant_id,environment,ref)).fetchall()
        elif kind=="REFUND":
            matches=db.execute("""SELECT r.id,-r.amount_cents,r.status,NULL FROM gateway_reversals r
                JOIN gateway_payment_attempts a ON a.id=r.attempt_id
                WHERE a.provider='cardpointe' AND a.merchant=? AND a.environment=?
                AND r.kind='refund' AND r.retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_refund_intents'").fetchone():
                matches+=db.execute("""SELECT r.id,-r.amount_cents,r.status,'checkout_refunds:' || r.refund_id
                    FROM gateway_refund_intents r JOIN gateway_payment_attempts a ON a.id=r.attempt_id
                    WHERE a.provider='cardpointe' AND a.merchant=? AND a.environment=?
                    AND r.kind='refund' AND r.retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_collection_refund_intents'").fetchone():
                matches+=db.execute("""SELECT r.id,-r.amount_cents,r.status,'invoice_adjustments:' || r.adjustment_id
                    FROM gateway_collection_refund_intents r JOIN gateway_payment_attempts a ON a.id=r.attempt_id
                    WHERE a.provider='cardpointe' AND a.merchant=? AND a.environment=?
                    AND r.kind='refund' AND r.retrieval_ref=?""",(gateway.merchant_id,environment,ref)).fetchall()
        item={"retref":ref,"amount_cents":amount,"kind":kind if kind in ("SALE","REFUND") else "other",
              "processor_status":processor_status if processor_status in ("Processed","Rejected","Pending") else "review",
              "local_id":None,"ledger_key":None,"match":"unmatched"}
        if len(matches)>1:
            item["match"]="ambiguous"
        elif matches:
            local_id,expected,local_status,ledger=matches[0]
            item.update(local_id=local_id,ledger_key=ledger)
            if expected!=amount:
                item["match"]="amount_mismatch"
            elif processor_status!="Processed":
                item["match"]="processor_review"
            elif environment=="production" and (local_status!="posted" or not ledger):
                item["match"]="ledger_review"
            elif environment=="uat" and local_status not in ("approved","verified","posted"):
                item["match"]="local_review"
            else:
                item["match"]="matched"
        rows.append(item)
    # Summary covers the provider's funding records, not just the transaction page.
    return {"environment":environment,"funding_date":funding_date,"page":number,
        "page_size":current,"may_have_more":current==size,"summary":totals,"rows":rows,
        "observed_bank_cents":bank_cents,
        "bank_difference_cents":None if bank_cents is None else bank_cents-totals["totalfunding_cents"],
        "bank_funding_verified":False,"ledger_changed":False}
