"""Conservative full reversals of unposted charges; never update the sales ledger."""
import uuid
from decimal import Decimal, InvalidOperation
if __package__:
    from . import gateway_attempts as attempts
    from . import cardpointe_execution as execution
    from .cardpointe import GatewayUncertain
else:
    import gateway_attempts as attempts
    import cardpointe_execution as execution
    from cardpointe import GatewayUncertain

SCHEMA="""CREATE TABLE IF NOT EXISTS gateway_reversals (
    id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL UNIQUE REFERENCES gateway_payment_attempts(id),
    actor TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('void','refund')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
    status TEXT NOT NULL CHECK(status IN ('sending','uncertain','review','verified')),
    retrieval_ref TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
)"""

def get(db,attempt_id):
    cursor=db.execute("SELECT * FROM gateway_reversals WHERE attempt_id=?",(attempt_id,))
    row=cursor.fetchone()
    return dict(zip((c[0] for c in cursor.description),row)) if row else None

def original_matches(evidence,row):
    return (isinstance(evidence,dict) and execution.reference(evidence)==row["retrieval_ref"]
        and evidence.get("merchid")==row["merchant"] and evidence.get("orderid",evidence.get("orderId"))==row["id"])

def select_operation(evidence,row):
    if not original_matches(evidence,row) or evidence.get("respstat")!="A" or evidence.get("timeoutresp"):
        raise ValueError("Original payment identity or approval is not verified.")
    if not execution.amount_matches(evidence.get("amount"),row["amount_cents"]):
        raise ValueError("Original amount changed.")
    state=str(evidence.get("setlstat","")).casefold()
    if state in ("authorized","queued for capture") and evidence.get("voidable")=="Y":
        return "void"
    if state=="accepted" and evidence.get("refundable")=="Y":
        return "refund"
    raise ValueError("Processor does not currently confirm a supported full reversal.")

def verified_refund(evidence, original, reversal):
    if not isinstance(evidence,dict):
        return None
    ref=execution.reference(evidence)
    if (not ref or ref==original["retrieval_ref"] or evidence.get("merchid")!=original["merchant"]
            or evidence.get("orderid",evidence.get("orderId"))!=reversal["id"]
            or evidence.get("respstat")!="A" or evidence.get("timeoutresp")
            or str(evidence.get("setlstat","")).casefold() not in ("queued for capture","accepted")):
        return None
    try:
        amount=Decimal(str(evidence.get("amount")))
        if not amount.is_finite() or amount*100 != -reversal["amount_cents"]:
            return None
    except (InvalidOperation,ValueError):
        return None
    return ref

def verify(gateway, original, reversal):
    if reversal["kind"]=="void":
        evidence=gateway.inquire(original["retrieval_ref"])
        return original["retrieval_ref"] if original_matches(evidence,original) and evidence.get("setlstat")=="Voided" else None
    evidence=gateway.inquire(reversal["retrieval_ref"]) if reversal["retrieval_ref"] else gateway.inquire_order(reversal["id"])
    if isinstance(evidence,list):
        if len(evidence)!=1:
            return None
        evidence=evidence[0]
    return verified_refund(evidence,original,reversal)

def write_outcome(db,reversal,status,ref=None):
    with attempts.transaction(db):
        current=get(db,reversal["attempt_id"])
        if current!=reversal:
            raise ValueError("Reversal changed during verification.")
        db.execute("UPDATE gateway_reversals SET status=?,retrieval_ref=COALESCE(?,retrieval_ref),updated_at=? WHERE id=?",
                   (status,ref,attempts.now(),reversal["id"]))
        return get(db,reversal["attempt_id"])

def identity(db,gateway,attempt_id,actor,*,administrator=False):
    original=attempts.get(db,attempt_id)
    if (original["environment"]!="uat" or original["provider"]!="cardpointe"
            or original["merchant"]!=gateway.merchant_id or (original["actor"]!=actor and administrator is not True)
            or original["status"]!="approved" or not original["retrieval_ref"]):
        raise ValueError("Only an approved, matching sandbox payment may be reversed.")
    return original

def reverse(db,gateway,attempt_id,actor,*,administrator=False):
    original=identity(db,gateway,attempt_id,actor,administrator=administrator)
    return reverse_verified_original(db,gateway,original,actor)

def reverse_verified_original(db,gateway,original,actor):
    """Caller verifies environment, merchant, scope and refund permission under the gateway lock."""
    attempt_id=original["id"]
    existing=get(db,attempt_id)
    if existing:
        return existing
    kind=select_operation(gateway.inquire(original["retrieval_ref"]),original)
    with attempts.transaction(db):
        if attempts.get(db,attempt_id)!=original:
            raise ValueError("Payment changed before reversal.")
        existing=get(db,attempt_id)
        if existing:
            return existing
        stamp=attempts.now()
        db.execute("INSERT INTO gateway_reversals VALUES(?,?,?,?,?,'sending',NULL,?,?)",
                   (uuid.uuid4().hex,attempt_id,actor,kind,original["amount_cents"],stamp,stamp))
        reversal=get(db,attempt_id)
    ref=None
    try:
        if kind=="void":
            gateway.void(original["retrieval_ref"])
        else:
            response=gateway.refund(original["retrieval_ref"],original["amount_cents"],order_id=reversal["id"])
            if isinstance(response,dict) and response.get("merchid")==original["merchant"]:
                ref=execution.reference(response)
        if ref:
            reversal=write_outcome(db,reversal,"sending",ref)
        verified=verify(gateway,original,reversal)
        return write_outcome(db,reversal,"verified" if verified else "review",verified)
    except GatewayUncertain:
        return write_outcome(db,reversal,"uncertain",ref)

def reconcile(db,gateway,attempt_id,actor,*,administrator=False):
    original=identity(db,gateway,attempt_id,actor,administrator=administrator)
    reversal=get(db,attempt_id)
    if not reversal or reversal["status"] not in ("review","uncertain"):
        raise ValueError("No recoverable reversal.")
    try:
        ref=verify(gateway,original,reversal)
    except GatewayUncertain:
        return reversal
    return write_outcome(db,reversal,"verified",ref) if ref else reversal


def history(db, attempt_ids):
    """Read the returns for rejected orders, tickets and account collections."""
    if not attempt_ids:
        return {}
    marks = ",".join("?" for _ in attempt_ids)
    rows = {}
    for table in ("gateway_reversals", "gateway_refund_intents", "gateway_collection_refund_intents"):
        cursor = db.execute(f"""SELECT attempt_id,id,kind,status,amount_cents,retrieval_ref
                              FROM {table} WHERE attempt_id IN ({marks})""", tuple(attempt_ids))
        for key, identifier, kind, status, cents, ref in cursor:
            rows.setdefault(key, []).append(dict(id=identifier, kind=kind, status=status,
                                                amount_cents=cents, retrieval_ref=ref))
    return rows


def recorded_return(returns, cents):
    if not returns:
        return None
    if any(r["status"] not in ("verified", "posted") for r in returns):
        return "review"
    total = sum(r["amount_cents"] for r in returns)
    if any(r["kind"] == "void" for r in returns):
        return "voided" if len(returns) == 1 and total == cents else "review"
    if total > cents or len({r["retrieval_ref"] for r in returns}) != len(returns):
        return "review"
    return "refunded" if total == cents else "partially_refunded"


def inspect_payment(gateway, original, returns, *, environment):
    """Compare processor evidence with recorded returns without changing the sale."""
    sale = execution.inspect_attempt(gateway, original, environment=environment)
    recorded = recorded_return(returns, original["amount_cents"])

    def review(reason):
        return {**sale, "observed_status": "review", "diagnostic": reason}

    if not recorded:
        if sale["observed_status"] == "voided":
            return review("Gateway reports a void but no matching POS reversal was found.")
        return sale
    if sale["observed_status"] in ("review", "uncertain"):
        return sale
    if recorded == "voided":
        if (sale["observed_status"] == "voided" and original["retrieval_ref"]
                and returns[0]["retrieval_ref"] == original["retrieval_ref"]):
            return sale
        return review("Recorded void does not match the gateway inquiry.")
    if recorded == "review" or sale["observed_status"] != "approved":
        return review("Check the original sale and its reversal records.")
    # A settled refund has its own reference and negative amount. The original
    # approved sale alone cannot establish whether money was returned.
    try:
        for item in returns:
            ref = item["retrieval_ref"]
            if not ref or verify(gateway, original, item) != ref:
                return review("A recorded refund could not be matched at the gateway.")
    except GatewayUncertain:
        return review("Refund inquiry unavailable. Check again before taking action.")
    return {**sale, "observed_status": recorded}
