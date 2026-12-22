"""Display-only payment details. Never persist a token, full number, or raw response."""
import json
import re

SCHEMA = """CREATE TABLE IF NOT EXISTS gateway_card_display (
    attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES gateway_payment_attempts(id) ON DELETE CASCADE,
    last_four TEXT NOT NULL CHECK(length(last_four)=4 AND last_four GLOB '[0-9][0-9][0-9][0-9]'),
    brand TEXT,
    expiry TEXT CHECK(expiry IS NULL OR (length(expiry)=4 AND expiry GLOB '[01][0-9][0-9][0-9]'
        AND substr(expiry,1,2) BETWEEN '01' AND '12'))
)"""

# Clover sales have a different lifecycle and never create a gateway attempt.
CLOVER_SCHEMA = """CREATE TABLE IF NOT EXISTS clover_card_display (
    external_id TEXT PRIMARY KEY NOT NULL,
    last_four TEXT NOT NULL CHECK(length(last_four)=4 AND last_four GLOB '[0-9][0-9][0-9][0-9]'),
    brand TEXT,
    actor INTEGER NOT NULL, approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payment_id INTEGER UNIQUE REFERENCES payments(id) ON DELETE CASCADE
)"""


# An archived order is not evidence of a new payment. Never link these
# fields to a POS tender by amount, customer or suffix.
IMPORTED_SCHEMA = """CREATE TABLE IF NOT EXISTS imported_order_cards (
    entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id) ON DELETE CASCADE,
    last_four TEXT NOT NULL CHECK(length(last_four)=4 AND last_four GLOB '[0-9][0-9][0-9][0-9]'),
    brand TEXT, expiry TEXT CHECK(expiry IS NULL OR (length(expiry)=4 AND expiry GLOB '[01][0-9][0-9][0-9]'
        AND substr(expiry,1,2) BETWEEN '01' AND '12')),
    imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)"""

_BRANDS = {
    "mastercard": "MasterCard", "mc": "MasterCard", "visa": "Visa", "vi": "Visa",
    "amex": "American Express", "americanexpress": "American Express", "ax": "American Express",
    "discover": "Discover", "disc": "Discover", "ds": "Discover",
    "dinersclub": "Diners Club", "diners": "Diners Club", "dc": "Diners Club",
    "jcb": "JCB", "unionpay": "UnionPay", "maestro": "Maestro",
}


def initialize(db):
    for table, schema in (("gateway_card_display", SCHEMA), ("clover_card_display", CLOVER_SCHEMA)):
        db.execute(schema)
        if "brand" not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN brand TEXT")
    db.execute(IMPORTED_SCHEMA)
    for table in ("gateway_card_display", "clover_card_display", "imported_order_cards"):
        db.execute(f"CREATE INDEX IF NOT EXISTS {table}_last_four ON {table}(last_four)")


def brand(value):
    if isinstance(value, str) and len(value) <= 32:
        return _BRANDS.get(re.sub(r"[ _-]", "", value.casefold()))
    return None


def _four(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}", value))


def _expiry(value):
    if isinstance(value, str) and re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}", value):
        return value
    return None


def cardpointe(evidence, authorization=None, *, token=None, expiry=None):
    """Match masked accounts or CardSecure token suffixes from this authorization only."""
    suffixes, dates, brands = set(), set(), set()
    for response in (evidence, authorization, {"token": token, "expiry": expiry}):
        if not isinstance(response, dict):
            continue
        for key in ("account", "token", "cardNumber"):
            number = response.get(key)
            if not isinstance(number, str):
                continue
            if (_four(number) or re.fullmatch(r"[*Xx•]{3,23}[0-9]{4}", number)
                    or (key != "cardNumber" and re.fullmatch(r"9[0-9]{15}", number))):
                suffixes.add(number[-4:])
        for key in ("cardtype", "cardType", "accttype", "acctType"):
            if name := brand(response.get(key)):
                brands.add(name)
        date = _expiry(response.get("expiry"))
        if date:
            dates.add(date)
    if len(suffixes) == 1:
        return (suffixes.pop(), dates.pop() if len(dates) == 1 else None,
                brands.pop() if len(brands) == 1 else None)
    return None


def stripe(intent):
    charge = intent.get("latest_charge")
    if not isinstance(charge, dict) or charge.get("payment_intent") != intent["id"]:
        return None
    details = charge.get("payment_method_details")
    if not isinstance(details, dict) or details.get("type") not in ("card", "card_present"):
        return None
    card = details.get(details["type"])
    if not isinstance(card, dict) or not _four(card.get("last4")):
        return None
    network = brand(card.get("brand"))
    month, year = card.get("exp_month"), card.get("exp_year")
    if type(month) is int and 1 <= month <= 12 and type(year) is int and 2000 <= year <= 2099:
        return card["last4"], f"{month:02}{year % 100:02}", network
    return card["last4"], None, network


def save(db, attempt_id, card):
    """Called inside the verified approval transaction, before any receipt is generated."""
    if card and _four(card[0]):
        network = brand(card[2]) if len(card) == 3 else None
        db.execute("INSERT INTO gateway_card_display(attempt_id,last_four,expiry,brand) VALUES(?,?,?,?)",
                   (attempt_id, card[0], _expiry(card[1]), network))


def save_clover(db, sale, last, network=None):
    if _four(last):
        db.execute("INSERT INTO clover_card_display(external_id,last_four,actor,brand) VALUES(?,?,?,?)",
                   (sale["external_id"], last, sale["actor"], brand(network)))


def label(last_four):
    return f"Card ending {last_four}" if _four(last_four) else ""


def attempt_label(db, attempt_id):
    row = db.execute("SELECT last_four FROM gateway_card_display WHERE attempt_id=?", (attempt_id,)).fetchone()
    return label(row[0]) if row else ""


# Card details belong to the posted tender. A single House Account tender can
# be allocated to several invoices, each with its own payment and collection ID.
_LINK = """
    FROM payments p
    LEFT JOIN invoice_collections c ON c.payment_id=p.id AND c.entity_id=p.entity_id
    LEFT JOIN gateway_payment_attempts g ON g.status='posted' AND g.ledger_key=CASE WHEN c.account_request_key IS NULL
        THEN 'payments:' || p.id ELSE 'account:' || c.account_request_key END
    LEFT JOIN gateway_card_display d ON d.attempt_id=g.id
    LEFT JOIN clover_card_display cl ON cl.payment_id=p.id
    WHERE (d.last_four IS NOT NULL OR cl.last_four IS NOT NULL) AND p.amount>0 AND """


def matching_order_ids(db, last):
    """Find candidate IDs by indexed suffix. The caller applies order visibility rules."""
    if not _four(last):
        return set()
    # Follow the same posted tenders as _LINK, starting at the matching cards.
    # Keep the exact ledger-key comparison even when using its numeric ID for lookup.
    rows = db.execute("""
        WITH posted AS (
            SELECT g.ledger_key FROM gateway_card_display d
            JOIN gateway_payment_attempts g ON g.id=d.attempt_id
            WHERE d.last_four=?1 AND g.status='posted'
        )
        SELECT entity_id FROM imported_order_cards WHERE last_four=?1
        UNION ALL
        SELECT p.entity_id FROM clover_card_display cl JOIN payments p ON p.id=cl.payment_id
        WHERE cl.last_four=?1 AND p.amount>0
        UNION ALL
        SELECT p.entity_id FROM posted g
        JOIN payments p ON p.id=CAST(substr(g.ledger_key,length('payments:')+1) AS INTEGER)
            AND g.ledger_key='payments:' || p.id
        WHERE p.amount>0 AND NOT EXISTS (
            SELECT 1 FROM invoice_collections c WHERE c.payment_id=p.id AND c.entity_id=p.entity_id
                AND c.account_request_key IS NOT NULL)
        UNION ALL
        SELECT p.entity_id FROM posted g
        JOIN invoice_collections c ON c.account_request_key=substr(g.ledger_key,length('account:')+1)
            AND g.ledger_key='account:' || c.account_request_key
        JOIN payments p ON p.id=c.payment_id AND p.entity_id=c.entity_id
        WHERE p.amount>0""", (last,))
    return {row[0] for row in rows}


def by_order(db, ids):
    """Load all card labels for a customer ledger in one indexed query."""
    rows = db.execute("SELECT p.entity_id,p.id,coalesce(d.last_four,cl.last_four)" + _LINK +
                      "p.entity_id IN (SELECT value FROM json_each(?)) ORDER BY p.id", (json.dumps(list(ids)),))
    result = {}
    for eid, pid, last in rows:
        if _four(last):
            result.setdefault(eid, {})[pid] = label(last)
    return result


def payment_labels(db, eid):
    return by_order(db, [eid]).get(eid, {})


def event_label(db, event):
    order = re.fullmatch(r"order:([0-9]+):([0-9]+)", event)
    collection = re.fullmatch(r"collection:([0-9]+)", event)
    if order:
        return payment_labels(db, int(order[1])).get(int(order[2]), "")
    if collection:
        row = db.execute("SELECT d.last_four" + _LINK + "c.id=?", (int(collection[1]),)).fetchone()
        return label(row[0]) if row else ""
    return ""


def floranext(fields):
    """Read one labeled card block. No free-text searching or PAN truncation."""
    values = {}
    for key, value in fields:
        key = str(key).strip().casefold().rstrip(":").replace("_", " ")
        if key not in {"card type", "credit card number", "expiration date"}:
            continue
        if key in values:
            return None, True
        values[key] = value.strip() if isinstance(value, str) else ""
    if "credit card number" not in values:
        return None, False
    masked = re.fullmatch(r"(?:[xX*•]{4}[- ]?){3}([0-9]{4})", values["credit card number"])
    if not masked:
        return None, True
    network = brand(values.get("card type"))
    date = values.get("expiration date", "")
    match = re.fullmatch(r"(0[1-9]|1[0-2])/20([0-9]{2})", date)
    expiry = "".join(match.groups()) if match else None
    review = bool((date and not expiry) or (values.get("card type") and not network))
    return (masked[1], expiry, network), review


def save_imported(db, eid, card):
    last, expiry, network = card
    if not _four(last) or _expiry(expiry) != expiry or brand(network) != network:
        return False
    prior = db.execute("SELECT last_four,expiry,brand FROM imported_order_cards WHERE entity_id=?", (eid,)).fetchone()
    if prior:
        if any(a and b and a != b for a, b in zip(prior, card)):
            return False
        db.execute("""UPDATE imported_order_cards SET expiry=coalesce(expiry,?), brand=coalesce(brand,?)
                      WHERE entity_id=?""", (expiry, network, eid))
    else:
        db.execute("INSERT INTO imported_order_cards(entity_id,last_four,expiry,brand) VALUES(?,?,?,?)",
                   (eid, last, expiry, network))
    return True


def _audit_entry(pid, last, expiry, network, actor, at, *, admin, imported=False):
    value = label(last)
    row = {"at": at, "actor": actor, "tbl": "orders" if imported else "payments",
           "row_id": str(pid), "field": "Floranext card" if imported else "Payment card",
           "old": None, "new": value}
    if admin:
        date = f"{expiry[:2]}/20{expiry[2:]}" if _expiry(expiry) else None
        row["card"] = {"type": brand(network), "number": f"xxxx-xxxx-xxxx-{last}",
                       "expiration": date, "source": "Floranext" if imported else "POS"}
        if date:
            row["new"] += f" expires {date}"
    return row


def audit_rows(db, eid, *, admin):
    """Only the dedicated administrator audit response includes expiration."""
    rows = db.execute("""SELECT p.id,coalesce(d.last_four,cl.last_four),d.expiry,
                       coalesce(d.brand,cl.brand),coalesce(g.actor,cl.actor),
                       coalesce(g.updated_at,cl.approved_at)""" + _LINK +
                      "p.entity_id=? ORDER BY p.id DESC", (eid,))
    for pid, last, expiry, network, actor, at in rows:
        if _four(last):
            yield _audit_entry(pid, last, expiry, network, actor, at, admin=admin)
    if admin:
        row = db.execute("""SELECT last_four,expiry,brand,imported_at FROM imported_order_cards
                            WHERE entity_id=?""", (eid,)).fetchone()
        if row and _four(row[0]):
            yield _audit_entry(eid, row[0], row[1], row[2], "Floranext", row[3], admin=True, imported=True)
