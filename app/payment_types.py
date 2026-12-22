"""Payment choices and stable reporting keys for current and imported tenders."""

from hashlib import sha256
import re


SCHEMA = """CREATE TABLE IF NOT EXISTS payment_types (
    code TEXT PRIMARY KEY, name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
)"""
SPLIT = "split"
HOUSE = "house_account"
COD = "cod"
WRITE_OFF = "write_off"
WRITE_OFF_CATEGORIES = {"complimentary": "Complimentary arrangement", "promotion": "Promotion",
                        "donation": "Donation", "internal": "Internal use", "other": "Other"}
STANDARD = {"cash": "Cash", "credit_card": "Credit", "check": "Check", HOUSE: "House Account"}
ALIASES = {
    "cash": "cash", "check": "check", "cheque": "check", "check / money order": "check", "checkmo": "check",
    "credit": "credit_card", "credit card": "credit_card", "credit card (saved)": "credit_card",
    "credit card (new)": "credit_card", "credit_card": "credit_card",
    "house account": HOUSE, "house_account": HOUSE, "houseaccount": HOUSE,
    "on account": HOUSE, "charge to account": HOUSE, "ha": HOUSE, "apayment_house": HOUSE,
}
# Existing API clients and records can still use these values.
LEGACY = {"recorded", "other", "debit_card", "prepaid_card", "card", "FSN", "store_credit"}
LEGACY_LABELS = {
    "store_credit": "Store credit", "recorded": "Recorded payment", "other": "Other", "debit_card": "Debit card",
    "prepaid_card": "Prepaid card", "card": "Card (unspecified)", "FSN": "FSN",
}
UNCLASSIFIED = "unclassified"


def normalize(label):
    return " ".join(str(label or "").split())


def check_number(value, method):
    """Keep check references as text, including leading zeros."""
    if identity(method)[0] != "check" or value is None or value == "":
        return None
    if not isinstance(value, str) or len(value.strip()) > 40 or any(not c.isprintable() for c in value):
        raise ValueError("Enter a check number of up to 40 printable characters.")
    return value.strip() or None


def archive_label(label):
    return re.sub(r"^Paid by\s+", "", normalize(label), flags=re.IGNORECASE)


def custom_code(name):
    return "custom-" + sha256(name.casefold().encode()).hexdigest()[:24]


def identity(label):
    name = archive_label(label)
    if name.casefold() in {"cod", "cash on delivery", "cash on delivery (cod)"}:
        return COD, "COD"
    if name.casefold() in {"write_off", "write off", "write-off", "writeoff"}:
        return WRITE_OFF, "Write Off"
    if name == "store_credit":
        return "store_credit", "Store credit"
    if not name or name.casefold() in {"online", "unclassified", "multiple"}:
        return UNCLASSIFIED, "Unclassified payment"
    if code := ALIASES.get(name.casefold()):
        return code, STANDARD[code]
    if name.casefold() == "fsn":
        name = "FSN"
    elif name.casefold() == "apayment_wire_out":
        name = "Wire Service"
    if name in LEGACY_LABELS:
        name = LEGACY_LABELS[name]
    if name.startswith("custom-"):
        return name, "Unclassified payment"
    return custom_code(name), name


def configured(db):
    return {row["code"]: dict(row) for row in db.execute(
        "SELECT code,name,active FROM payment_types ORDER BY name COLLATE NOCASE")}


def choices(db, *, include_inactive=False):
    rows = [{"code": key, "name": name, "active": True, "custom": False} for key, name in STANDARD.items()]
    rows.extend({**row, "active": bool(row["active"]), "custom": True} for row in configured(db).values()
                if include_inactive or row["active"])
    return {"rows": rows, "credit_mode": "offline"}


def add(db, value):
    if not isinstance(value, str):
        raise ValueError("Enter a name for the payment type.")
    name = normalize(value)
    if not 1 <= len(name) <= 100 or re.search(r"[\x00-\x1f\x7f]", name):
        raise ValueError("Enter a payment type name of up to 100 characters.")
    code, _ = identity(name)
    if not code.startswith("custom-") or name.casefold().startswith("custom-"):
        raise ValueError("This name is reserved for a standard payment type.")
    if db.execute("SELECT 1 FROM payment_types WHERE code=?", (code,)).fetchone():
        raise ValueError("This payment type already exists. Change its availability in the list.")
    db.execute("INSERT INTO payment_types(code,name) VALUES (?,?)", (code, name))
    return code, name


def set_active(db, code, active):
    if type(active) is not bool:
        raise ValueError("Choose whether the payment type is available.")
    row = db.execute("SELECT active FROM payment_types WHERE code=?", (code,)).fetchone()
    if row is None:
        raise LookupError("Custom payment type not found.")
    db.execute("UPDATE payment_types SET active=? WHERE code=?", (int(active), code))
    return bool(row["active"])


def tender_code(value, *, default=None):
    if value is None or value == "":
        return default
    if not isinstance(value, str) or len(value) > 120:
        raise ValueError("Choose a supported payment type.")
    return ALIASES.get(normalize(value).casefold(), value)


def validate_tender(db, code):
    if code in STANDARD and code != HOUSE:
        return
    if code in LEGACY:
        return
    if code in {COD, WRITE_OFF}:
        raise ValueError("This order classification is not money received.")
    if code == HOUSE:
        raise ValueError("Choose a payment received. Use House Account to bill a customer at checkout.")
    if not db.execute("SELECT 1 FROM payment_types WHERE code=? AND active", (code,)).fetchone():
        raise ValueError("Choose an available payment type.")


def checkout_method(db, body, *, required=False):
    payment = body.get("payment")
    method = tender_code(payment.get("method")) if isinstance(payment, dict) else None
    selected = tender_code(body.get("payment_method"))
    if method and selected and method != selected:
        raise ValueError("Choose the same payment type for the order and payment.")
    method = method or selected
    if body.get("charge_to_house_account"):
        if method not in (None, HOUSE):
            raise ValueError("Choose House Account when charging a customer account.")
        return HOUSE
    if method is None and not required and payment is None:
        return None  # Totals can be previewed before making a payment choice.
    if method is None:
        raise ValueError("Select a payment type before completing the order.")
    if method == HOUSE:
        raise ValueError("Use Charge to House Account to bill a customer account.")
    if method == SPLIT:
        if payment is not None or "ha" in str(body.get("channel_suffix") or "").lower().split("-"):
            raise ValueError("Record each split payment separately on the saved ticket.")
        return SPLIT
    if method == WRITE_OFF:
        if payment is not None or "ha" in str(body.get("channel_suffix") or "").lower().split("-"):
            raise ValueError("Write-off orders cannot accept a payment or charge a house account.")
        return WRITE_OFF
    if method == COD:
        if payment is not None or "ha" in str(body.get("channel_suffix") or "").lower().split("-"):
            raise ValueError("COD is unpaid and cannot be charged to a house account.")
        return COD
    if method not in STANDARD and not db.execute(
            "SELECT 1 FROM payment_types WHERE code=? AND active", (method,)).fetchone():
        raise ValueError("Select an available payment type before completing the order.")
    return method


def label(db, code):
    if code is None:
        return None
    if code == SPLIT:
        return "Split Payment"
    if code == WRITE_OFF:
        return "Write Off"
    if code == COD:
        return "COD"
    if code in STANDARD:
        return STANDARD[code]
    row = db.execute("SELECT name FROM payment_types WHERE code=?", (code,)).fetchone()
    return row["name"] if row else identity(code)[1]

def write_off_details(body):
    category = body.get("write_off_category")
    reason = body.get("write_off_reason")
    if not isinstance(category, str) or category not in WRITE_OFF_CATEGORIES:
        raise ValueError("Choose a write-off category.")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or not reason.strip().isprintable():
        raise ValueError("Enter a one-line write-off reason (up to 500 characters).")
    return WRITE_OFF_CATEGORIES[category], reason.strip()
