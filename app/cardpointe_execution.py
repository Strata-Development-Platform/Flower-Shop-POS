"""Internal gateway execution; not exposed to checkout until ledger integration."""
import re
from decimal import Decimal, InvalidOperation
if __package__:
    from . import gateway_attempts as attempts
    from .cardpointe import GatewayUncertain
else:
    import gateway_attempts as attempts
    from cardpointe import GatewayUncertain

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

def classify_inquiry(response, attempt):
    if not isinstance(response,dict):
        return "review", None
    ref = reference(response)
    order = response.get("orderid",response.get("orderId"))
    if (not ref or response.get("merchid") != attempt["merchant"] or order != attempt["id"]
            or (attempt["retrieval_ref"] and ref != attempt["retrieval_ref"])):
        return "review", None
    if response.get("respcode") == "62" or response.get("timeoutresp"):
        return "review", ref
    if response.get("respstat") == "B" and response.get("setlstat") == "Declined":
        return "declined", ref
    if (response.get("respstat") == "A" and amount_matches(response.get("amount"),attempt["amount_cents"])
            and response.get("setlstat") == "Queued for Capture"):
        return "approved", ref
    return "review", ref

def execute(db, gateway, attempt_id, *, token, environment):
    row = attempts.get(db,attempt_id)
    # Caller must supply a trusted configured gateway, not browser-derived identity.
    if row["provider"] != "cardpointe" or row["merchant"] != gateway.merchant_id or row["environment"] != environment:
        raise ValueError("Gateway identity does not match payment attempt.")
    if not isinstance(token,str) or not re.fullmatch(r"9[0-9]{15}",token):
        raise ValueError("Expected CardSecure token.")
    if not attempts.claim(db,attempt_id):
        return attempts.get(db,attempt_id)
    try:
        response = gateway.authorize(token=token,cents=row["amount_cents"],order_id=attempt_id,capture=True)
        ref = reference(response) if isinstance(response,dict) else None
        if not ref or response.get("merchid") != row["merchant"]:
            return attempts.record(db,attempt_id,status="review")
        evidence = gateway.inquire(ref)
        status, verified_ref = classify_inquiry(evidence,{**row,"retrieval_ref":ref})
        return attempts.record(db,attempt_id,status=status,retrieval_ref=verified_ref or ref)
    except GatewayUncertain:
        return attempts.record(db,attempt_id,status="uncertain")
