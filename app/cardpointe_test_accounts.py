"""Dedicated synthetic customer accounts for sandbox house-account testing."""
import re

PREFIX = 'SANDBOX TEST - '
LABEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._-]{0,59}')

SCHEMA = """CREATE TABLE IF NOT EXISTS cardpointe_test_accounts (
    customer_id INTEGER PRIMARY KEY REFERENCES customers(customer_id),
    created_by INTEGER NOT NULL REFERENCES staff_accounts(id),
    created_at TEXT NOT NULL
)"""
ORDER_SCHEMA = """CREATE TABLE IF NOT EXISTS cardpointe_test_account_orders (
    entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
    customer_id INTEGER NOT NULL REFERENCES cardpointe_test_accounts(customer_id)
)"""


def initialize(db):
    db.execute(SCHEMA)
    db.execute(ORDER_SCHEMA)


def is_test_account(db, customer_id):
    if type(customer_id) is not int or customer_id <= 0:
        return False
    if not db.execute('SELECT 1 FROM cardpointe_test_accounts WHERE customer_id=?', (customer_id,)).fetchone():
        return False
    # Never accept an account that has been merged into, or includes, another account.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_account_links'").fetchone():
        if db.execute('SELECT 1 FROM customer_account_links WHERE customer_id=? OR primary_customer_id=?',
                      (customer_id,customer_id)).fetchone():
            return False
    return True


def validate_rename(db, customer_id, name):
    """Keep the visible warning on marked accounts, including older database upgrades."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_test_accounts'").fetchone():
        return
    if db.execute('SELECT 1 FROM cardpointe_test_accounts WHERE customer_id=?', (customer_id,)).fetchone():
        if not name.startswith(PREFIX) or not LABEL.fullmatch(name[len(PREFIX):]):
            raise ValueError('Keep the SANDBOX TEST - prefix followed by a short test account name.')


def create(pos, db, label, actor_id):
    """Create and mark a new synthetic customer in one caller-owned transaction."""
    if not db.in_transaction:
        raise ValueError('Test account creation requires a write transaction.')
    if not isinstance(label,str) or not LABEL.fullmatch(label.strip()):
        raise ValueError('Enter a short test-account name using letters and numbers.')
    if type(actor_id) is not int or actor_id<=0:
        raise ValueError('An administrator is required.')
    customer_id=pos.create_customer_record(db,{'name':PREFIX+label.strip()})
    db.execute('INSERT INTO cardpointe_test_accounts VALUES(?,?,?)',(customer_id,actor_id,pos.now_iso()))
    pos.audit(db,'cardpointe_test_accounts',customer_id,'create',None,'sandbox test account')
    return {'customer_id':customer_id,'name':PREFIX+label.strip()}


def record_order(db, customer_id, entity_id):
    if not db.in_transaction or not is_test_account(db,customer_id):
        raise ValueError('A dedicated sandbox test account is required.')
    row=db.execute('SELECT customer_id FROM orders WHERE entity_id=?',(entity_id,)).fetchone()
    if not row or row[0]!=customer_id:
        raise ValueError('Test order does not belong to the sandbox test account.')
    db.execute('INSERT INTO cardpointe_test_account_orders VALUES(?,?)',(entity_id,customer_id))


def validate_allocations(db, customer_id, allocations):
    if not is_test_account(db,customer_id) or not isinstance(allocations,list) or not allocations:
        raise ValueError('Choose a dedicated sandbox test account with test invoices.')
    for allocation in allocations:
        eid=allocation.get('entity_id') if isinstance(allocation,dict) else None
        if type(eid) is not int or not db.execute('''SELECT 1 FROM cardpointe_test_account_orders t
                JOIN orders o ON o.entity_id=t.entity_id WHERE t.entity_id=? AND t.customer_id=?
                AND o.customer_id=t.customer_id''',(eid,customer_id)).fetchone():
            raise ValueError('Only invoices created for this sandbox test account may be paid.')
