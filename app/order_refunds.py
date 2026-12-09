"""Record checkout refunds without rewriting the original tender."""
import re

if __package__:
    from .financials import cents
else:
    from financials import cents


REMOVAL_SCHEMA = """CREATE TABLE IF NOT EXISTS refunded_order_removals (
    entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
    removed_at TEXT NOT NULL, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id)
)"""


if __package__:
    from . import gateway_checkout
else:
    import gateway_checkout

def can_approve(user):
    return user.admin or (user.location is not None and user.allows("approve_refunds"))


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
    db.execute(REMOVAL_SCHEMA)


def removed(db, eid):
    return db.execute("SELECT 1 FROM refunded_order_removals WHERE entity_id=?", (eid,)).fetchone() is not None


def validate_request(key, payment_id, amount, reason):
    if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key)
            or type(payment_id) is not int or type(amount) is not int or amount <= 0
            or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500):
        raise ValueError("Choose a payment, a positive refund amount, and a reason.")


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


def record(db, eid, user, key, payment_id, amount, reason, posted_at):
    validate_request(key, payment_id, amount, reason)
    identity = (payment_id, user.location, user.register, user.id, amount, reason.strip())
    previous = db.execute("""SELECT r.*, p.entity_id FROM checkout_refunds r
                              JOIN payments p ON p.id=r.payment_id WHERE request_key=?""", (key,)).fetchone()
    if previous:
        fields = ("payment_id", "location_id", "register_id", "staff_id", "cents", "reason")
        if previous["entity_id"] != eid or tuple(previous[field] for field in fields) != identity:
            raise ValueError("This refund reference is already in use.")
        return previous["id"], True
    if gateway_checkout.linked_payment(db, payment_id):
        raise ValueError('Use the verified gateway refund workflow for this payment.')
    available = next((row for row in refundable(db, eid, user.location) if row["id"] == payment_id), None)
    if not available or amount > available["remaining_cents"]:
        raise ValueError("Refund exceeds the remaining payment at this location.")
    row = db.execute("""INSERT INTO checkout_refunds
        (request_key,payment_id,location_id,register_id,staff_id,cents,reason,posted_at)
        VALUES (?,?,?,?,?,?,?,?)""", (key, *identity, posted_at))
    return row.lastrowid, False


def refundable_collections(db, eid, location):
    return [dict(row) for row in db.execute("""
        SELECT c.id,c.method,c.cents,c.fee_cents,c.fee_tax_cents,
               c.cents-coalesce(sum(a.cents),0) AS remaining_cents,
               coalesce(sum(a.fee_cents),0) AS refunded_fee_cents,
               coalesce(sum(a.fee_tax_cents),0) AS refunded_tax_cents
        FROM invoice_collections c LEFT JOIN invoice_adjustments a ON a.collection_id=c.id
        WHERE c.entity_id=? AND c.location_id=?
        GROUP BY c.id HAVING remaining_cents>0 ORDER BY c.id
    """, (eid, location))]


def collection_fees(payment, amount, refunded, refunded_fee, refunded_tax):
    if refunded + amount > payment["cents"]:
        raise ValueError("Refund exceeds the remaining collection.")
    fee = (refunded + amount) * payment["fee_cents"] // payment["cents"] - refunded_fee
    tax = (refunded + amount) * payment["fee_tax_cents"] // payment["cents"] - refunded_tax
    return fee, tax


def record_collection(db, eid, user, body, posted_at):
    key, payment_id, amount, reason = (body.get(field) for field in ("request_key", "payment_id", "cents", "reason"))
    validate_request(key, payment_id, amount, reason)
    identity = (eid, payment_id, user.location, user.register, user.id, "refund", amount, reason.strip())
    if previous := db.execute("SELECT * FROM invoice_adjustments WHERE request_key=?", (key,)).fetchone():
        fields = ("entity_id", "collection_id", "location_id", "register_id", "staff_id", "kind", "cents", "reason")
        if tuple(previous[field] for field in fields) != identity or body.get("expected_refund_cents") != (
                amount + previous["fee_cents"] + previous["fee_tax_cents"]):
            raise ValueError("This refund reference is already in use.")
        return previous["id"], True
    if gateway_checkout.linked_order(db, eid):
        raise ValueError("Gateway-linked orders require verified processor refund handling.")
    payment = next((row for row in refundable_collections(db, eid, user.location) if row["id"] == payment_id), None)
    if payment is None:
        raise ValueError("Choose a collection with a refundable balance at this location.")
    fee, tax = collection_fees(payment, amount, payment["cents"] - payment["remaining_cents"],
                               payment["refunded_fee_cents"], payment["refunded_tax_cents"])
    if body.get("expected_refund_cents") != amount + fee + tax:
        raise ValueError("Review the updated refund total, including card fees and tax.")
    record_id = db.execute("""INSERT INTO invoice_adjustments
        (request_key,entity_id,collection_id,location_id,register_id,staff_id,kind,cents,reason,posted_at,fee_cents,fee_tax_cents)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", (key, *identity, posted_at, fee, tax)).lastrowid
    return record_id, False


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


def restore_collection_credit(pos, db, eid, adjustment_id, amount):
    """Restore redeemed credit once across both ticket and Accounting refunds."""
    row = db.execute('SELECT c.method FROM invoice_adjustments a JOIN invoice_collections c ON c.id=a.collection_id WHERE a.id=? AND a.entity_id=?',
                     (adjustment_id, eid)).fetchone()
    if not row or row['method'] != pos.store_credit.METHOD:
        return None
    key = f'refund:{adjustment_id}'
    prior = db.execute('SELECT id FROM store_credit_entries WHERE source_key=?', (key,)).fetchone()
    if prior:
        return prior['id']
    if __package__:
        from . import customer_accounts
    else:
        import customer_accounts
    order = db.execute('SELECT customer_id,increment_id FROM orders WHERE entity_id=?', (eid,)).fetchone()
    cid = customer_accounts.order_links(db).get(eid, order['customer_id'])
    cid = customer_accounts.links(db).get(cid, cid)
    return pos.store_credit.post(pos, db, cid, amount, source_key=key,
        reference=order['increment_id'], entity_id=eid, method=pos.store_credit.METHOD)
