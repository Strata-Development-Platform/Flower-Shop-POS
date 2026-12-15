"""Private, frozen product details for staff review of website orders.

Photos belong to the order records, independently of the editable website media
library. The original checkout contains their immutable names and internal
recipes; public checkout responses must continue to use their explicit allowlists.
"""
import hashlib
import re

if __package__:
    from . import financials
else:
    import financials


PHOTO_SCHEMA = """CREATE TABLE IF NOT EXISTS web_order_product_photos (
    name TEXT PRIMARY KEY, mime TEXT NOT NULL, data BLOB NOT NULL,
    created_at TEXT NOT NULL)"""
PHOTO = re.compile(r"[a-f0-9]{32}\.(?:jpg|png|webp)")
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
TOTAL_FIELDS = ("subtotal_cents", "delivery_cents", "tax_cents", "fee_cents", "amount_cents")


def migrate(db):
    db.execute(PHOTO_SCHEMA)


def text(value, limit):
    return value if isinstance(value, str) and len(value) <= limit and "\0" not in value else ""


def catalog_recipe(db, sku):
    """Read only the dedicated internal recipe, never website marketing copy."""
    row = db.execute("SELECT recipe FROM catalog WHERE sku=?", (sku,)).fetchone()
    return text(row["recipe"], 12000) if row else ""


def photo_name(value):
    return value if isinstance(value, str) and PHOTO.fullmatch(value) else ""


def valid_photo(row, name):
    if not row or row["mime"] not in EXTENSIONS or not isinstance(row["data"], bytes):
        return False
    return name == hashlib.sha256(row["data"]).hexdigest()[:32] + "." + EXTENSIONS[row["mime"]]


def retain_photos(db, body):
    """Copy a new quote's photos in its write transaction, before its digest.

    Historical checkout JSON is never passed here. Missing media stays missing;
    it must not later be substituted with the current product image.
    """
    for item in body.get("items", []):
        name = photo_name(item.get("photo"))
        item["photo"] = ""
        if not name:
            continue
        saved = db.execute("SELECT mime,data FROM web_order_product_photos WHERE name=?", (name,)).fetchone()
        if saved:
            if valid_photo(saved, name):
                item["photo"] = name
            continue
        original = db.execute("SELECT mime,data FROM storefront_photos WHERE name=?", (name,)).fetchone()
        if not valid_photo(original, name):
            continue
        db.execute("INSERT INTO web_order_product_photos VALUES(?,?,?,datetime('now'))",
                   (name, original["mime"], original["data"]))
        item["photo"] = name


def nonnegative_cents(value):
    return value if type(value) is int and value >= 0 else None


def money_cents(value):
    amount = financials.cents(value)
    return nonnegative_cents(amount)


def review_items(db, source, key, items):
    """Allowlist staff presentation from saved lines; do not consult the catalog."""
    if not isinstance(items, list):
        return []
    rows = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        quantity = item.get("qty", item.get("quantity"))
        quantity = quantity if type(quantity) is int and quantity > 0 else None
        unit = (nonnegative_cents(item.get("unit_cents")) if "unit_cents" in item
                else money_cents(item.get("price")))
        name = photo_name(item.get("photo"))
        saved_photo = name and db.execute("SELECT 1 FROM web_order_product_photos WHERE name=?", (name,)).fetchone()
        rows.append({"name": text(item.get("name"), 500), "sku": text(item.get("sku"), 500),
                     "variant": text(item.get("variant"), 500), "qty": quantity, "quantity": quantity,
                     "price": f"{unit // 100}.{unit % 100:02d}" if unit is not None else None,
                     "unit_cents": unit, "line_total_cents": unit * quantity if unit is not None and quantity else None,
                     "recipe": text(item.get("recipe"), 12000), "is_addon": item.get("is_addon") is True,
                     "product_slug": text(item.get("product_slug"), 90),
                     "photo_url": f"/api/web-orders/{source}/{key}/items/{index}/photo" if saved_photo else ""})
    return rows


def review_totals(body, items, amount=None):
    """Use captured totals, or only facts available in an older saved checkout."""
    captured = nonnegative_cents(amount)
    saved = body.get("web_order_totals")
    if isinstance(saved, dict):
        fields = TOTAL_FIELDS[:-1] + (("wire_fee_cents",) if "wire_fee_cents" in saved else ()) + ("amount_cents",)
        totals = {field: nonnegative_cents(saved.get(field)) for field in fields}
        if (all(value is not None for value in totals.values())
                and sum(totals[field] for field in fields[:-1]) == totals["amount_cents"]
                and captured in (None, totals["amount_cents"])):
            return totals
    subtotal = (sum(item["line_total_cents"] for item in items)
                if items and all(item["line_total_cents"] is not None for item in items) else None)
    return {"subtotal_cents": subtotal, "delivery_cents": money_cents(body.get("delivery_charge")),
            "tax_cents": None, "fee_cents": None, "amount_cents": captured}


def review_details(db, source, key, body, details, amount=None):
    items = review_items(db, source, key, body.get("items"))
    return {**details, "items": items, "totals": review_totals(body, items, amount)}
