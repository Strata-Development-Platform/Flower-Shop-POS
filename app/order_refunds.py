"""Record checkout refunds without rewriting the original tender."""
import re

if __package__:
    from .financials import cents
else:
    from financials import cents


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS checkout_refunds (
        id INTEGER PRIMARY KEY, request_key TEXT NOT NULL UNIQUE,
        payment_id INTEGER NOT NULL REFERENCES payments(id),
        location_id INTEGER NOT NULL REFERENCES locations(id),
        register_id INTEGER NOT NULL REFERENCES registers(id),
        staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
        cents INTEGER NOT NULL CHECK(cents > 0),
        reason TEXT NOT NULL, posted_at TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS checkout_refunds_payment ON checkout_refunds(payment_id)")


def refundable(db, eid, location):
    return [dict(row) for row in db.execute("""
        SELECT p.id, p.method, CAST(round(p.amount*100) AS INTEGER)
               - coalesce(sum(r.cents),0) AS remaining_cents
        FROM payments p JOIN orders o USING (entity_id)
        LEFT JOIN checkout_refunds r ON r.payment_id=p.id
        WHERE p.entity_id=? AND p.source='clone' AND o.source='clone'
            AND p.amount>0 AND coalesce(p.collection_location_id,1)=?
        GROUP BY p.id HAVING remaining_cents>0 ORDER BY p.id
    """, (eid, location))]


def record(db, eid, user, key, payment_id, amount, reason, posted_at, limit=None):
    if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key)
            or type(payment_id) is not int or type(amount) is not int or amount <= 0
            or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500):
        raise ValueError("Choose a payment, a positive refund amount, and a reason.")
    identity = (payment_id, user.location, user.register, user.id, amount, reason.strip())
    previous = db.execute("""SELECT r.*, p.entity_id FROM checkout_refunds r
                              JOIN payments p ON p.id=r.payment_id WHERE request_key=?""", (key,)).fetchone()
    if previous:
        fields = ("payment_id", "location_id", "register_id", "staff_id", "cents", "reason")
        if previous["entity_id"] != eid or tuple(previous[field] for field in fields) != identity:
            raise ValueError("This refund reference is already in use.")
        return previous["id"], True
    available = next((row for row in refundable(db, eid, user.location) if row["id"] == payment_id), None)
    if not available or amount > available["remaining_cents"]:
        raise ValueError("Refund exceeds the remaining payment at this location.")
    if limit is not None:
        refunded = db.execute("SELECT coalesce(sum(cents),0) FROM checkout_refunds WHERE payment_id=?",
                              (payment_id,)).fetchone()[0]
        if refunded + amount > limit:
            raise PermissionError("This refund exceeds the manager limit.")
    row = db.execute("""INSERT INTO checkout_refunds
        (request_key,payment_id,location_id,register_id,staff_id,cents,reason,posted_at)
        VALUES (?,?,?,?,?,?,?,?)""", (key, *identity, posted_at))
    return row.lastrowid, False


def can_cancel(db, order):
    eid = order["entity_id"]
    if order["source"] != "clone":
        return False
    if db.execute("""SELECT 1 FROM payments p WHERE p.entity_id=? AND (
        p.amount IS NULL OR p.amount<=0 OR
        (p.source='clone' AND CAST(round(p.amount*100) AS INTEGER) !=
            coalesce((SELECT sum(r.cents) FROM checkout_refunds r WHERE r.payment_id=p.id),0)) OR
        (p.source='pos-collection' AND NOT EXISTS (SELECT 1 FROM invoice_collections c WHERE c.payment_id=p.id)) OR
        p.source NOT IN ('clone','pos-collection')
    )""", (eid,)).fetchone():
        return False
    if db.execute("""SELECT 1 FROM invoice_collections c WHERE c.entity_id=? AND
        (c.cents,c.fee_cents,c.fee_tax_cents) != (SELECT coalesce(sum(a.cents),0),
         coalesce(sum(a.fee_cents),0),coalesce(sum(a.fee_tax_cents),0)
         FROM invoice_adjustments a WHERE a.collection_id=c.id AND a.kind='refund')
    """, (eid,)).fetchone():
        return False
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='imported_payment_activity'").fetchone():
        if db.execute("SELECT 1 FROM imported_payment_activity WHERE entity_id=?", (eid,)).fetchone():
            return False
    # Header-only historical evidence must be reviewed instead of assumed refunded.
    tender = db.execute("SELECT coalesce(sum(amount),0) FROM payments WHERE entity_id=? AND source='clone'", (eid,)).fetchone()[0]
    return (cents(order["total_paid"]) or 0) <= (cents(tender) or 0)
