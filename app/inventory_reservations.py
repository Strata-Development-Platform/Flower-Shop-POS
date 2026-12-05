"""Transactional stock holds for counted products.

Callers must hold a write transaction. A hold stays in place until its caller
explicitly releases or consumes it; expiry is deliberately not automatic because
a payment outcome can be uncertain.
"""
import json
from uuid import uuid4

SCHEMA = """CREATE TABLE IF NOT EXISTS inventory_reservations (
    request_key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('reserved','consumed','released')),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"""
LINES = """CREATE TABLE IF NOT EXISTS inventory_reservation_lines (
    request_key TEXT NOT NULL REFERENCES inventory_reservations(request_key),
    sku TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0),
    PRIMARY KEY(request_key, sku))"""
CONSUMED = """CREATE TABLE IF NOT EXISTS inventory_consumed_items (
    request_key TEXT NOT NULL, sku TEXT NOT NULL, catalog_token TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK(quantity > 0),
    PRIMARY KEY(request_key, sku))"""


def migrate(db):
    db.execute(SCHEMA)
    db.execute(LINES)
    db.execute(CONSUMED)
    columns = {row[1] for row in db.execute('PRAGMA table_info(catalog)')}
    if columns and 'inventory_token' not in columns:
        db.execute('ALTER TABLE catalog ADD COLUMN inventory_token TEXT')


def protect_catalog_change(db, sku, *, new_sku=None, quantity=None, deleting=False):
    """Keep active holds valid while an operator edits the catalog."""
    if not db.in_transaction:
        raise ValueError("Stock changes require a write transaction.")
    held = db.execute("""SELECT coalesce(sum(l.quantity),0) FROM inventory_reservation_lines l
        JOIN inventory_reservations r ON r.request_key=l.request_key
        WHERE l.sku=? AND r.state='reserved'""", (sku,)).fetchone()[0]
    if held and (deleting or quantity not in (None, -1) and quantity < held):
        raise ValueError("This product has reserved stock. Resolve its orders before deleting it or reducing its quantity below the reserved amount.")
    if new_sku and new_sku != sku:
        db.execute("""UPDATE inventory_reservation_lines SET sku=? WHERE sku=? AND request_key IN
            (SELECT request_key FROM inventory_reservations WHERE state='reserved')""", (new_sku, sku))


def reserve(db, key, requested):
    if not db.in_transaction:
        raise ValueError("Stock reservations require a write transaction.")
    if not isinstance(key, str) or not key or len(key) > 120 or not isinstance(requested, dict):
        raise ValueError("Invalid stock reservation.")
    if any(not isinstance(sku, str) or not sku or type(qty) is not int or not 0 < qty <= 10000000
           for sku, qty in requested.items()):
        raise ValueError("Invalid stock quantities.")
    fingerprint = json.dumps(requested, sort_keys=True, separators=(",", ":"))
    old = db.execute("SELECT fingerprint,state FROM inventory_reservations WHERE request_key=?", (key,)).fetchone()
    if old:
        if old[0] != fingerprint:
            raise ValueError("This stock reservation belongs to a different order.")
        return old[1]
    tracked = []
    for sku, quantity in requested.items():
        row = db.execute("SELECT stock_quantity,stock_status FROM catalog WHERE sku=?", (sku,)).fetchone()
        if not row:
            raise ValueError("A catalog product is unavailable.")
        if row[1] == 'out-of-stock':
            raise ValueError("A product is out of stock.")
        if row[0] in (None, -1):
            continue
        held = db.execute("""SELECT coalesce(sum(l.quantity),0) FROM inventory_reservation_lines l
            JOIN inventory_reservations r ON r.request_key=l.request_key
            WHERE l.sku=? AND r.state='reserved'""", (sku,)).fetchone()[0]
        if quantity > row[0] - held:
            raise ValueError("Not enough stock is available.")
        tracked.append((key, sku, quantity))
    db.execute("INSERT INTO inventory_reservations(request_key,fingerprint,state) VALUES (?,?,'reserved')", (key, fingerprint))
    db.executemany("INSERT INTO inventory_reservation_lines VALUES (?,?,?)", tracked)
    return 'reserved'


def settle(db, key, action):
    if not db.in_transaction or action not in ('consume', 'release'):
        raise ValueError("Invalid stock reservation action.")
    row = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", (key,)).fetchone()
    if not row:
        raise ValueError("Stock reservation not found.")
    target = 'consumed' if action == 'consume' else 'released'
    if row[0] == target:
        return target
    if row[0] != 'reserved':
        raise ValueError("This stock reservation is already closed.")
    if action == 'consume':
        for sku, quantity in db.execute("SELECT sku,quantity FROM inventory_reservation_lines WHERE request_key=?", (key,)).fetchall():
            current = db.execute("SELECT stock_quantity FROM catalog WHERE sku=?", (sku,)).fetchone()
            if current and current[0] in (None, -1):
                continue
            db.execute("UPDATE catalog SET inventory_token=? WHERE sku=? AND inventory_token IS NULL", (uuid4().hex, sku))
            token = db.execute("SELECT inventory_token FROM catalog WHERE sku=?", (sku,)).fetchone()
            result = db.execute("UPDATE catalog SET stock_quantity=stock_quantity-? WHERE sku=? AND stock_quantity>=?",
                                (quantity, sku, quantity))
            if result.rowcount != 1:
                raise ValueError("Reserved stock changed. Review this order before completing it.")
            db.execute("INSERT INTO inventory_consumed_items VALUES(?,?,?,?)", (key, sku, token[0], quantity))
    db.execute("UPDATE inventory_reservations SET state=? WHERE request_key=?", (target, key))
    return target


def release_for_order(db, entity_id):
    request = db.execute("SELECT request_key FROM storefront_requests WHERE order_id=? AND status='draft'", (entity_id,)).fetchone()
    if not request:
        return
    key = "web:" + request[0]
    hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", (key,)).fetchone()
    if hold and hold[0] == 'reserved':
        settle(db, key, 'release')


def restock_options(db, entity_id):
    """Only offer items with an unambiguous original product identity."""
    keys = {'pos:' + str(entity_id)}
    keys.update('web:' + row[0] for row in db.execute(
        "SELECT request_key FROM storefront_requests WHERE order_id=?", (entity_id,)))
    keys.update('card:' + row[0] for row in db.execute("""SELECT g.checkout_key FROM gateway_payment_attempts g
        JOIN payments p ON g.ledger_key='payments:' || p.id WHERE p.entity_id=? AND g.status='posted'""", (entity_id,)))
    rows = []
    for key in sorted(keys):
        for sku, token, quantity in db.execute("SELECT sku,catalog_token,quantity FROM inventory_consumed_items WHERE request_key=?", (key,)):
            matches = db.execute("SELECT sku,name,stock_quantity FROM catalog WHERE inventory_token=?", (token,)).fetchall()
            if len(matches) != 1 or matches[0][2] in (None, -1):
                continue
            product = matches[0]
            rows.append({'reference': key, 'original_sku': sku, 'sku': product[0],
                         'name': product[1], 'quantity': quantity})
    return rows


def restock_selected(db, options, selected):
    if not isinstance(selected, list):
        raise ValueError('Choose valid items to return to stock.')
    choices = {(row['reference'], row['original_sku']): row for row in options}
    seen = set()
    for item in selected:
        if not isinstance(item, dict):
            raise ValueError('Choose valid items to return to stock.')
        key = (item.get('reference'), item.get('original_sku'))
        count = item.get('quantity')
        if any(not isinstance(part, str) for part in key) or key in seen or key not in choices or type(count) is not int or not 0 < count <= choices[key]['quantity']:
            raise ValueError('Review the quantities being returned to stock.')
        seen.add(key)
        db.execute('UPDATE catalog SET stock_quantity=stock_quantity+? WHERE sku=?', (count, choices[key]['sku']))
    return [choices[(item['reference'], item['original_sku'])]['sku'] for item in selected]


def consume_for_order(db, entity_id):
    request = db.execute("SELECT request_key FROM storefront_requests WHERE order_id=? AND status='draft'", (entity_id,)).fetchone()
    if not request:
        return []
    key = "web:" + request[0]
    hold = db.execute("SELECT state,fingerprint FROM inventory_reservations WHERE request_key=?", (key,)).fetchone()
    if not hold:
        return []
    if hold[0] != 'reserved':
        raise ValueError("This website order's stock hold is closed. Review its inventory before completing the draft.")
    reserved = dict(db.execute("SELECT sku,quantity FROM inventory_reservation_lines WHERE request_key=?", (key,)))
    actual = {}
    original = json.loads(hold[1])
    for sku, quantity, tracked, catalog_sku in db.execute("""SELECT i.sku,i.qty,c.stock_quantity,c.sku FROM order_items i
            LEFT JOIN catalog c ON c.sku=i.sku WHERE i.entity_id=?""", (entity_id,)):
        if sku in original and catalog_sku is None:
            raise ValueError("A product in this draft is no longer in the catalog. Review the order before completing it.")
        if tracked in (None, -1):
            continue
        if quantity is None or quantity <= 0 or int(quantity) != quantity:
            raise ValueError("Review the counted quantities on this website order.")
        actual[sku] = actual.get(sku, 0) + int(quantity)
    if actual != reserved:
        for sku, quantity in actual.items():
            row = db.execute("SELECT stock_quantity,stock_status FROM catalog WHERE sku=?", (sku,)).fetchone()
            other = db.execute("""SELECT coalesce(sum(l.quantity),0) FROM inventory_reservation_lines l
                JOIN inventory_reservations r ON r.request_key=l.request_key
                WHERE l.sku=? AND r.state='reserved' AND r.request_key<>?""", (sku, key)).fetchone()[0]
            if not row or row[0] in (None, -1) or quantity > row[0] - other or (row[1] == 'out-of-stock' and quantity > reserved.get(sku, 0)):
                raise ValueError("Not enough stock is available for the updated website draft.")
        db.execute("DELETE FROM inventory_reservation_lines WHERE request_key=?", (key,))
        db.executemany("INSERT INTO inventory_reservation_lines VALUES (?,?,?)", [(key, sku, quantity) for sku, quantity in actual.items()])
    settle(db, key, 'consume')
    return list(actual)


def consume_pos_sale(db, entity_id):
    """Consume counted POS items in the same transaction that creates the sale."""
    requested = {}
    for sku, quantity in db.execute("""SELECT i.sku,i.qty FROM order_items i
            JOIN catalog c ON c.sku=i.sku WHERE i.entity_id=? AND c.stock_quantity IS NOT NULL AND c.stock_quantity<>-1""", (entity_id,)):
        if quantity is None or quantity <= 0 or int(quantity) != quantity:
            raise ValueError("Counted catalog products require a whole-number quantity.")
        requested[sku] = requested.get(sku, 0) + int(quantity)
    if not requested:
        return []
    key = "pos:" + str(entity_id)
    if reserve(db, key, requested) != 'reserved':
        raise ValueError("This sale's stock reservation is already closed.")
    settle(db, key, 'consume')
    return list(requested)


def reserve_pos_checkout(db, request_key, items):
    """Hold counted catalog items inside the gateway-attempt transaction."""
    from decimal import Decimal, InvalidOperation
    requested = {}
    for item in items:
        sku = item.get('sku')
        if not sku:
            continue
        if not isinstance(sku, str):
            raise ValueError("Choose a valid catalog SKU.")
        row = db.execute("SELECT stock_quantity FROM catalog WHERE sku=?", (sku,)).fetchone()
        if not row or row[0] in (None, -1):
            continue
        try:
            quantity = Decimal(str(item.get('qty', 1)))
            if not quantity.is_finite() or quantity <= 0 or quantity != quantity.to_integral_value() or quantity > 10000000:
                raise ValueError
            count = int(quantity)
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Counted catalog products require a whole-number quantity.") from None
        requested[sku] = requested.get(sku, 0) + count
    if requested:
        if reserve(db, 'card:' + request_key, requested) != 'reserved':
            raise ValueError("This checkout's stock hold is already closed.")


def release_declined_payment(db, request_key):
    attempt = db.execute("SELECT status FROM gateway_payment_attempts WHERE checkout_key=?", (request_key,)).fetchone()
    hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:' + request_key,)).fetchone()
    if attempt and attempt[0] == 'declined' and hold and hold[0] == 'reserved':
        settle(db, 'card:' + request_key, 'release')
