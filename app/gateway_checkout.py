"""Internal checkout linkage. No public charging endpoint or activation."""
import hashlib
import json
from decimal import Decimal, InvalidOperation

if __package__:
    from . import gateway_attempts
else:
    import gateway_attempts

def context_digest(body, *, staff_id, location_id, register_id, amount_cents):
    # The caller must pass a normalized server-validated checkout, without credentials.
    return hashlib.sha256(json.dumps({
        "body": body, "staff_id": staff_id, "location_id": location_id,
        "register_id": register_id, "amount_cents": amount_cents,
    }, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def validate_approved(db, attempt_id, *, checkout_key, actor, context_hash, amount_cents):
    if not isinstance(attempt_id, str) or len(attempt_id) != 32:
        raise ValueError("Invalid approved payment reference.")
    row = gateway_attempts.get(db, attempt_id)
    if (row["provider"] != "cardpointe" or row["environment"] != "production" or row["status"] != "approved"
            or row["checkout_key"] != checkout_key or row["actor"] != actor
            or row["context_hash"] != context_hash or row["amount_cents"] != amount_cents):
        raise ValueError("Approved gateway payment does not match this checkout.")
    return row

def bind_payment(db, attempt_id, *, payment_id, entity_id, context_hash,
                 checkout_key, actor, location_id, register_id, amount_cents):
    """Bind an approved attempt to the native checkout payment within its transaction."""
    if not db.in_transaction:
        raise ValueError("Payment linkage requires an active transaction.")
    attempt = gateway_attempts.get(db, attempt_id)
    if (attempt["checkout_key"], attempt["actor"], attempt["context_hash"], attempt["amount_cents"]) != (
            checkout_key, actor, context_hash, amount_cents):
        raise ValueError("Approved payment does not match this checkout.")
    if attempt["environment"] != "production":
        raise ValueError("Sandbox payments cannot enter the sales ledger.")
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
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_payment_attempts'").fetchone():
        return False
    return bool(db.execute("SELECT 1 FROM gateway_payment_attempts WHERE ledger_key=?",
                           (f"payments:{payment_id}",)).fetchone())

def linked_order(db, entity_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='gateway_payment_attempts'").fetchone():
        return False
    return bool(db.execute("""SELECT 1 FROM payments p JOIN gateway_payment_attempts g
        ON g.ledger_key='payments:' || p.id WHERE p.entity_id=?""", (entity_id,)).fetchone())
