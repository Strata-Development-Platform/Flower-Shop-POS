"""Display-only fields for verified gateway payments. Never persist a token or raw response."""
import json
import re

SCHEMA = """CREATE TABLE IF NOT EXISTS gateway_card_display (
    attempt_id TEXT PRIMARY KEY NOT NULL REFERENCES gateway_payment_attempts(id) ON DELETE CASCADE,
    last_four TEXT NOT NULL CHECK(length(last_four)=4 AND last_four GLOB '[0-9][0-9][0-9][0-9]'),
    expiry TEXT CHECK(expiry IS NULL OR (length(expiry)=4 AND expiry GLOB '[01][0-9][0-9][0-9]'
        AND substr(expiry,1,2) BETWEEN '01' AND '12'))
)"""

# Clover sales have a different lifecycle and never create a gateway attempt.
CLOVER_SCHEMA = """CREATE TABLE IF NOT EXISTS clover_card_display (
    external_id TEXT PRIMARY KEY NOT NULL,
    last_four TEXT NOT NULL CHECK(length(last_four)=4 AND last_four GLOB '[0-9][0-9][0-9][0-9]'),
    actor INTEGER NOT NULL, approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payment_id INTEGER UNIQUE REFERENCES payments(id) ON DELETE CASCADE
)"""


def _four(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9]{4}", value))


def _expiry(value):
    if isinstance(value, str) and re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}", value):
        return value
    return None


def cardpointe(evidence, authorization=None, *, token=None, expiry=None):
    """Match masked accounts or CardSecure token suffixes from this authorization only."""
    suffixes, dates = set(), set()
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
        date = _expiry(response.get("expiry"))
        if date:
            dates.add(date)
    if len(suffixes) == 1:
        return suffixes.pop(), dates.pop() if len(dates) == 1 else None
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
    month, year = card.get("exp_month"), card.get("exp_year")
    if type(month) is int and 1 <= month <= 12 and type(year) is int and 2000 <= year <= 2099:
        return card["last4"], f"{month:02}{year % 100:02}"
    return card["last4"], None


def save(db, attempt_id, card):
    """Called inside the verified approval transaction, before any receipt is generated."""
    if card and _four(card[0]):
        db.execute("INSERT INTO gateway_card_display(attempt_id,last_four,expiry) VALUES(?,?,?)",
                   (attempt_id, card[0], _expiry(card[1])))


def save_clover(db, sale, last):
    if _four(last):
        db.execute("INSERT INTO clover_card_display(external_id,last_four,actor) VALUES(?,?,?)",
                   (sale["external_id"], last, sale["actor"]))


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


def audit_rows(db, eid, *, admin):
    """Only the dedicated administrator audit response includes expiration."""
    rows = db.execute("""SELECT p.id,coalesce(d.last_four,cl.last_four),d.expiry,
                       coalesce(g.actor,cl.actor),coalesce(g.updated_at,cl.approved_at)""" + _LINK +
                      "p.entity_id=? ORDER BY p.id DESC", (eid,))
    for pid, last, expiry, actor, at in rows:
        if not _four(last):
            continue
        value = label(last)
        if admin and _expiry(expiry):
            value += f" expires {expiry[:2]}/20{expiry[2:]}"
        yield {"at": at, "actor": actor, "tbl": "payments", "row_id": str(pid),
               "field": "Payment card", "old": None, "new": value}
