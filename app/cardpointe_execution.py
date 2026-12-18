"""Internal gateway execution; not exposed to checkout until ledger integration."""
import logging
import re
from decimal import Decimal, InvalidOperation
if __package__:
    from . import gateway_attempts as attempts
    from .cardpointe import GatewayUncertain, validate_billing
else:
    import gateway_attempts as attempts
    from cardpointe import GatewayUncertain, validate_billing

def amount_matches(value, cents):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value):
        return False
    try:
        return Decimal(value)*100 == cents
    except InvalidOperation:
        return False

def reference(response):
    value = response.get("retref")
    return value if isinstance(value,str) and re.fullmatch(r"[0-9]{12}",value) else None

def response_summary(response):
    # Only bounded protocol codes may leave the gateway boundary.
    if not isinstance(response, dict):
        return "Unexpected response format."
    parts = ["Gateway replied."]
    for key, pattern in (("respstat", "[ABC]"), ("respcode", "[A-Za-z0-9]{1,4}")):
        value = response.get(key)
        if isinstance(value, str) and re.fullmatch(pattern, value):
            parts.append(f"{key}={value}.")
    return " ".join(parts)


def classify_inquiry(response, attempt, diagnostics=None, *, inspect_void=False):
    def result(status, ref, reason):
        if diagnostics is not None:
            diagnostics.append(response_summary(response) + " " + reason)
        return status, ref

    if not isinstance(response, dict):
        return result("review", None, "Expected one transaction.")
    ref = reference(response)
    order = response.get("orderid", response.get("orderId"))
    if not ref:
        return result("review", None, "Missing or invalid retrieval reference.")
    if response.get("merchid") != attempt["merchant"]:
        return result("review", None, "Merchant ID missing or mismatched.")
    if order != attempt["id"]:
        return result("review", None, "Order ID missing or mismatched.")
    if attempt["retrieval_ref"] and ref != attempt["retrieval_ref"]:
        return result("review", None, "Retrieval reference mismatch.")
    if response.get("respcode") == "62" or response.get("timeoutresp"):
        return result("review", ref, "Gateway reported a timeout indicator.")
    # A void may zero or omit the amount. Only read-only inspection may
    # recognize it, after identity checks and before the sale amount check.
    if inspect_void and response.get("setlstat") == "Voided":
        amount = response.get("amount")
        if type(amount) in (int, float) and amount == 0:
            amount = "0"
        if (attempt["retrieval_ref"] == ref and response.get("respstat") == "A"
                and response.get("respcode") in (None, "000")
                and (amount in (None, "") or amount_matches(amount, 0)
                     or amount_matches(amount, attempt["amount_cents"]))):
            return result("voided", ref, "Void verified.")
        return result("review", ref, "Conflicting void evidence.")
    if not amount_matches(response.get("amount"), attempt["amount_cents"]):
        return result("review", ref, "Amount missing, malformed or mismatched.")
    settlement = response.get("setlstat")
    if response.get("respstat") == "C" and settlement == "Declined":
        return result("declined", ref, "Decline verified.")
    if response.get("respstat") == "A" and settlement in ("Queued for Capture", "Accepted"):
        return result("approved", ref, "Approval verified.")
    return result("review", ref, "Response and settlement statuses do not confirm approval or decline.")


def execute(db, gateway, attempt_id, *, token, environment, expiry=None, receipt_preview=False, ecommerce=False, billing=None):
    row = attempts.get(db,attempt_id)
    # Caller must supply a trusted configured gateway, not browser-derived identity.
    if row["provider"] != "cardpointe" or row["merchant"] != gateway.merchant_id or row["environment"] != environment:
        raise ValueError("Gateway identity does not match payment attempt.")
    if not isinstance(token,str) or not re.fullmatch(r"9[0-9]{15}",token):
        raise ValueError("Expected CardSecure token.")
    if expiry is not None and (not isinstance(expiry,str) or not re.fullmatch(r'(0[1-9]|1[0-2])[0-9]{2}',expiry)):
        raise ValueError('Invalid card expiration.')
    if (type(receipt_preview) is not bool or
            (receipt_preview and (environment!="uat" or not isinstance(gateway.base,str) or
             not re.fullmatch(r"https://[A-Za-z0-9-]+-uat\.cardconnect\.com/cardconnect/rest/",gateway.base,re.IGNORECASE)))):
        raise ValueError("Receipt preview is restricted to sandbox payments.")
    if type(ecommerce) is not bool:
        raise ValueError("Invalid payment origin.")
    if billing is not None:
        if not ecommerce:
            raise ValueError("Billing verification requires an ecommerce payment.")
        billing = validate_billing(billing)
    if not attempts.claim(db,attempt_id):
        return attempts.get(db,attempt_id)
    ref = None
    stage = "authorization"
    log = logging.getLogger(__name__)
    try:
        extra={"receipt":True} if receipt_preview else {}
        if ecommerce:
            extra["ecommerce"] = True
        if billing is not None:
            extra["billing"] = billing
        response = gateway.authorize(token=token,cents=row["amount_cents"],order_id=attempt_id,capture=True,expiry=expiry,**extra)
        ref = reference(response) if isinstance(response,dict) else None
        if not ref or response.get("merchid") != row["merchant"]:
            reason = "Missing or invalid retrieval reference." if not ref else "Merchant ID missing or mismatched."
            log.warning("CardPointe attempt=%s authorization %s %s", attempt_id, response_summary(response), reason)
            return attempts.record(db,attempt_id,status="review")
        stage = "verification"
        evidence = gateway.inquire(ref)
        details = []
        status, verified_ref = classify_inquiry(evidence,{**row,"retrieval_ref":ref},details)
        if status == "review":
            log.warning("CardPointe attempt=%s authorization %s verification %s", attempt_id, response_summary(response), details[0])
        card = attempts.card_display.cardpointe(evidence, response, token=token, expiry=expiry)
        return attempts.record(db,attempt_id,status=status,retrieval_ref=verified_ref or ref,card=card)
    except GatewayUncertain as exc:
        log.warning("CardPointe attempt=%s %s %s", attempt_id, stage,
                    getattr(exc, "diagnostic", "Gateway result unavailable."))
        return attempts.record(db,attempt_id,status="uncertain",retrieval_ref=ref)

def inquiry_evidence(gateway, row, *, environment, diagnostics=None, inspect_void=False, cards=None):
    """Read-only inquiry; never authorize, capture, or update a local attempt.
    A missing or ambiguous response is not proof of a decline.
    """
    if (row["provider"] != "cardpointe" or row["merchant"] != gateway.merchant_id
            or row["environment"] != environment):
        raise ValueError("Gateway identity does not match payment attempt.")
    if row["status"] == "pending":
        return "not_submitted", None
    try:
        if row["retrieval_ref"]:
            response = gateway.inquire(row["retrieval_ref"])
        else:
            response = gateway.inquire_order(row["id"])
            if isinstance(response, list):
                if len(response) != 1:
                    if diagnostics is not None:
                        diagnostics.append(f"Gateway returned {len(response)} matching transactions. Expected one.")
                    return "review", None
                response = response[0]
        result = classify_inquiry(response, row, diagnostics, inspect_void=inspect_void)
        if cards is not None and result[0] == "approved":
            cards.append(attempts.card_display.cardpointe(response))
        return result
    except GatewayUncertain as exc:
        if diagnostics is not None:
            diagnostics.append(getattr(exc, "diagnostic", "Gateway result unavailable."))
        return "uncertain", None

def inspect_attempt(gateway, row, *, environment):
    details = []
    status, ref = inquiry_evidence(gateway,row,environment=environment,diagnostics=details,inspect_void=True)
    result = {"observed_status":status,"retrieval_reference_verified":bool(ref)}
    if status in ("review", "uncertain") and details:
        result["diagnostic"] = details[0]
    return result

def inspect_test_receipt(gateway,row,*,environment):
    """Read-only UAT evidence preview; never return or retain raw receipt data."""
    if (environment!="uat" or row["environment"]!="uat" or row["provider"]!="cardpointe"
            or row["merchant"]!=gateway.merchant_id or row["status"]!="approved"
            or not row["retrieval_ref"] or not isinstance(gateway.base,str)
            or not re.fullmatch(r"https://[A-Za-z0-9-]+-uat\.cardconnect\.com/cardconnect/rest/",gateway.base,re.IGNORECASE)):
        raise ValueError("An approved sandbox payment is required.")
    evidence=gateway.inquire(row["retrieval_ref"])
    status,ref=classify_inquiry(evidence,row)
    if status!="approved" or ref!=row["retrieval_ref"]:
        raise ValueError("Sandbox payment evidence does not match.")
    def code(name,pattern):
        value=evidence.get(name)
        return value if isinstance(value,str) and re.fullmatch(pattern,value) else None
    receipt=evidence.get("receiptData") or evidence.get("receiptObj")
    emv=evidence.get("emvTagData")
    return {"amount_cents":row["amount_cents"],"retrieval_reference":ref,
            "authorization_code":code("authcode",r"[A-Za-z0-9]{1,6}"),
            "avs_code":code("avsresp",r"[A-Za-z0-9]{1,2}"),
            "cvv_code":code("cvvresp",r"[A-Za-z0-9]"),
            "receipt_data_present":isinstance(receipt,(dict,list)) and bool(receipt),
            "emv_data_present":isinstance(emv,str) and bool(emv)}

def reconcile(db, gateway, attempt_id, *, environment):
    """Resolve an uncertain/review attempt using read-only processor evidence.
    Sending attempts are deliberately excluded: an active sender may still own them.
    Never authorize or post accounting entries from this operation.
    """
    row = attempts.get(db,attempt_id)
    if row["status"] not in ("uncertain","review"):
        raise ValueError("Only uncertain or review attempts may be reconciled.")
    cards = []
    status,ref = inquiry_evidence(gateway,row,environment=environment,cards=cards)
    if status not in ("approved","declined") or not ref:
        return row
    with attempts.transaction(db):
        current=attempts.get(db,attempt_id)
        if current != row:
            raise ValueError("Attempt changed during inquiry.")
        db.execute("""UPDATE gateway_payment_attempts SET status=?,retrieval_ref=?,updated_at=?
                      WHERE id=?""",(status,ref,attempts.now(),attempt_id))
        if status == "approved" and cards:
            attempts.card_display.save(db, attempt_id, cards[0])
        return attempts.get(db,attempt_id)

def execute_terminal(db, gateway, terminal, hsn, attempt_id, *, environment="uat"):
    """Reserve before calling the terminal, verify through the gateway."""
    row=attempts.get(db,attempt_id)
    if (environment not in ("uat","production") or row["environment"]!=environment
            or getattr(terminal,"environment",None)!=environment or row["provider"]!="cardpointe"
            or row["merchant"]!=gateway.merchant_id or row["merchant"]!=terminal.merchant_id):
        raise ValueError("Terminal and gateway must share the configured merchant and environment.")
    if row["status"]!="pending":
        return row
    session=terminal.connect(hsn)
    ref=None
    try:
        if not attempts.claim(db,attempt_id):
            return attempts.get(db,attempt_id)
        try:
            response=terminal.authorize(hsn,session,cents=row["amount_cents"],order_id=attempt_id)
            ref=reference(response)
            if not ref or response.get("merchid")!=row["merchant"]:
                return attempts.record(db,attempt_id,status="review")
            evidence = gateway.inquire(ref)
            status,verified_ref=classify_inquiry(evidence,{**row,"retrieval_ref":ref})
            card = attempts.card_display.cardpointe(evidence, response)
            return attempts.record(db,attempt_id,status=status,retrieval_ref=verified_ref or ref,card=card)
        except GatewayUncertain:
            return attempts.record(db,attempt_id,status="uncertain",retrieval_ref=ref)
    finally:
        # Disconnect failure must not hide or reverse a recorded payment outcome.
        try:
            terminal.disconnect(hsn,session)
        except GatewayUncertain:
            pass
