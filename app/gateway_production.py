"""Internal production checkout service; deliberately not exposed by a route.

Only an approved integration may supply authoritative preflight results. No raw
card data, customer contact details, or tokens are persisted here.
"""
import re
if __package__:
    from . import gateway_attempts, cardpointe_execution
else:
    import gateway_attempts
    import cardpointe_execution

def reserve_and_authorize(db,gateway,preflight,*,actor,token=None,expiry=None):
    if (not isinstance(preflight,dict) or preflight.get("ok") is not True
            or preflight.get("charged") is not False or preflight.get("saved") is not False):
        raise ValueError("An authoritative unpaid checkout preflight is required.")
    if token is not None and (not isinstance(token,str) or not re.fullmatch(r"9[0-9]{15}",token)
            or not isinstance(expiry,str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}",expiry)):
        raise ValueError("Expected a valid hosted card token and expiration.")
    if not re.fullmatch(r"https://[A-Za-z0-9-]+\.cardconnect\.com/cardconnect/rest/",gateway.base):
        raise ValueError("Invalid production gateway endpoint.")
    if gateway.base.split(".cardconnect.com/",1)[0].lower().endswith("-uat"):
        raise ValueError("UAT credentials cannot authorize production checkout.")
    row=gateway_attempts.reserve_production(db,checkout_key=preflight["checkout_key"],
        merchant=gateway.merchant_id,amount_cents=preflight["amount_cents"],
        actor=actor,context_hash=preflight["context_hash"])
    if row["status"]=="pending" and token is not None:
        return cardpointe_execution.execute(db,gateway,row["id"],token=token,
            expiry=expiry,environment="production")
    return row
