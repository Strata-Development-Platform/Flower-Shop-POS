"""Immutable, signed identity for optional staff CardPointe checkout.

This record contains no card data or customer details. It outlives encrypted
checkout-draft retention so disabling new payments never prevents servicing an
existing payment against its original gateway.
"""
import hashlib
import hmac
import json
import re

SCHEMA = """CREATE TABLE IF NOT EXISTS cardpointe_pos_checkouts (
    checkout_key TEXT PRIMARY KEY,
    environment TEXT NOT NULL CHECK(environment IN ('uat','production')),
    merchant TEXT NOT NULL, site TEXT NOT NULL, actor TEXT NOT NULL,
    location_id INTEGER NOT NULL, register_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('order','register')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
    context_hash TEXT NOT NULL, created_at TEXT NOT NULL, signature TEXT NOT NULL
)"""

# The signed POS identity above is also used by existing-ticket payments.
# Keep the ticket target and reviewed balance digest separate from new-sale drafts.
TICKET_SCHEMA = """CREATE TABLE IF NOT EXISTS order_card_corrections (
    checkout_key TEXT PRIMARY KEY, entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
    digest TEXT NOT NULL, reason TEXT NOT NULL
)"""


FIELDS = ('checkout_key', 'environment', 'merchant', 'site', 'actor',
          'location_id', 'register_id', 'kind', 'amount_cents', 'context_hash', 'created_at')


def signature(secret, values):
    if not isinstance(secret, bytes) or len(secret) < 16:
        raise ValueError('Payment identity signing key unavailable.')
    encoded = json.dumps(values, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return hmac.new(secret, b'flowershop-pos/cardpointe/pos-checkout/v1\0' + encoded,
                    hashlib.sha256).hexdigest()


def validate(values):
    if (set(values) != set(FIELDS)
            or not isinstance(values['checkout_key'], str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', values['checkout_key'])
            or values['environment'] not in ('uat', 'production')
            or not isinstance(values['merchant'], str)
            or not re.fullmatch(r'[0-9]{1,32}', values['merchant'])
            or not isinstance(values['site'], str)
            or not re.fullmatch(r'[a-zA-Z0-9-]{1,63}', values['site'])
            or values['site'].lower().endswith('-uat') != (values['environment'] == 'uat')
            or not isinstance(values['actor'], str) or not values['actor'].isdecimal()
            or not values['actor'] or len(values['actor']) > 32
            or any(type(values[key]) is not int or values[key] <= 0
                   for key in ('location_id', 'register_id', 'amount_cents'))
            or values['kind'] not in ('order', 'register')
            or not isinstance(values['context_hash'], str)
            or not re.fullmatch(r'[a-f0-9]{64}', values['context_hash'])
            or not isinstance(values['created_at'], str)
            or not 1 <= len(values['created_at']) <= 80):
        raise ValueError('Invalid POS payment identity.')


def put(db, secret, *, preflight, environment, merchant, site, actor,
        location, register, kind, created_at):
    if not db.in_transaction:
        raise ValueError('POS payment identity requires the payment reservation transaction.')
    values = dict(checkout_key=preflight['checkout_key'], environment=environment,
                  merchant=merchant, site=site.casefold(), actor=actor,
                  location_id=location, register_id=register, kind=kind,
                  amount_cents=preflight['amount_cents'], context_hash=preflight['context_hash'],
                  created_at=created_at)
    validate(values)
    previous = get(db, secret, values['checkout_key'])
    if previous is not None:
        if previous != values:
            raise ValueError('POS payment identity differs from the original checkout.')
        return
    db.execute('INSERT INTO cardpointe_pos_checkouts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
               tuple(values[field] for field in FIELDS) + (signature(secret, values),))


def get(db, secret, key):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_pos_checkouts'").fetchone():
        return None
    cursor = db.execute('SELECT * FROM cardpointe_pos_checkouts WHERE checkout_key=?', (key,))
    row = cursor.fetchone()
    if row is None:
        return None
    values = dict(zip((column[0] for column in cursor.description), row))
    saved_signature = values.pop('signature')
    validate(values)
    if not isinstance(saved_signature, str) or not hmac.compare_digest(signature(secret, values), saved_signature):
        raise ValueError('POS payment identity cannot be verified.')
    return values


def matches(values, attempt):
    return bool(values and attempt['provider'] == 'cardpointe'
                and all(attempt[key] == values[key] for key in
                        ('checkout_key', 'environment', 'merchant', 'actor', 'amount_cents', 'context_hash', 'created_at')))
