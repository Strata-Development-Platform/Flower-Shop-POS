"""Confirmed overpayment credits and their use against account invoices."""
import json

if __package__:
    from . import staff
else:
    import staff


METHOD = "store_credit"
SCHEMA = """CREATE TABLE IF NOT EXISTS store_credit_entries (
    id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    source_key TEXT NOT NULL UNIQUE, entity_id INTEGER, reference TEXT,
    cents INTEGER NOT NULL CHECK(cents<>0), method TEXT NOT NULL, check_number TEXT,
    location_id INTEGER NOT NULL REFERENCES locations(id), staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
    register_id INTEGER REFERENCES registers(id), posted_at TEXT NOT NULL)"""


def migrate(db):
    db.execute(SCHEMA)
    db.execute("CREATE INDEX IF NOT EXISTS store_credit_customer ON store_credit_entries(customer_id)")


def customer_ids(db, customer_id):
    if __package__:
        from . import customer_accounts
    else:
        import customer_accounts
    aliases = customer_accounts.links(db)
    primary = aliases.get(customer_id, customer_id)
    return [primary, *(alias for alias, target in aliases.items() if target == primary and alias != primary)]


def history(db, customer_id):
    if customer_id is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='store_credit_entries'").fetchone():
        return []
    return [dict(row) for row in db.execute("SELECT * FROM store_credit_entries WHERE customer_id IN (SELECT value FROM json_each(?)) ORDER BY id DESC",
                                           (json.dumps(customer_ids(db, customer_id)),))]


def balance(db, customer_id):
    return sum(row["cents"] for row in history(db, customer_id))


def confirmed(body, excess):
    if "allow_store_credit" in body and type(body["allow_store_credit"]) is not bool:
        raise ValueError("Choose whether to keep the overpayment as store credit.")
    if "store_credit_cents" in body and (type(body["store_credit_cents"]) is not int or body["store_credit_cents"] != excess):
        raise ValueError("The overpayment changed. Review the updated amount before confirming store credit.")
    if not excess:
        return
    if body.get("allow_store_credit") is not True or type(body.get("store_credit_cents")) is not int or body["store_credit_cents"] != excess:
        raise ValueError(f"Payment exceeds the amount due by ${excess / 100:.2f}. Confirm this exact amount as store credit or correct the payment.")


def post(pos, db, customer_id, amount, *, source_key, reference, method, entity_id=None, check_number=None):
    if not customer_id or not db.execute("SELECT 1 FROM customers WHERE customer_id=?", (customer_id,)).fetchone():
        raise ValueError("Select a registered customer account before recording store credit.")
    if amount>0 and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_test_accounts'").fetchone() and db.execute(
            'SELECT 1 FROM cardpointe_test_accounts WHERE customer_id=?',(customer_id,)).fetchone():
        raise ValueError('Store credit is not available for sandbox test accounts.')
    if amount < 0 and -amount > balance(db, customer_id):
        raise ValueError("The customer does not have enough available store credit. Review the updated balance.")
    user = staff.CURRENT.get()
    entry = db.execute("""INSERT INTO store_credit_entries(customer_id,source_key,entity_id,reference,cents,method,
        check_number,location_id,staff_id,register_id,posted_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (customer_id,source_key,entity_id,reference,amount,method,check_number,user.location,user.id,user.register,pos.now_iso())).lastrowid
    pos.audit(db, "store_credit_entries", entry, "issued" if amount > 0 else "used", None,
              json.dumps({"customer_id":customer_id,"cents":amount,"source_key":source_key,"reference":reference}))
    return entry
