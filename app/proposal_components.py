"""Shared flower/supply catalog and independent, staff-only item recipes."""
from collections import Counter, defaultdict
from decimal import Decimal
import hashlib
import json
import re
import uuid

CATALOG = """CREATE TABLE IF NOT EXISTS proposal_components (
    id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)"""
RECIPES = """CREATE TABLE IF NOT EXISTS proposal_item_recipes (
    item_id INTEGER PRIMARY KEY REFERENCES proposal_items(id) ON DELETE CASCADE, data TEXT NOT NULL)"""
FORMAT = "flowershop-proposal-components-v1"
DEFAULTS = {"floral": "1.00", "supply": "1.00", "labor": "0.00"}


def exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def obj(value):
    if not isinstance(value, dict):
        raise ValueError("Expected a component record.")
    return value


def rows(value, maximum, minimum=1):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"Expected {minimum} to {maximum} entries.")
    return [obj(x) for x in value]


def text(value, maximum, required=False):
    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()) or "\x00" in value:
        raise ValueError(f"Check the name, label or notes (maximum {maximum} characters).")
    return value


def decimal(value, maximum=999999, positive=False):
    if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,2})?", str(value)):
        raise ValueError("Enter nonnegative amounts with at most two decimal places.")
    n = Decimal(str(value))
    if n > maximum or (positive and not n):
        raise ValueError("Check the quantity, cost, markup or labor percentage.")
    return f"{n:.2f}"


def kind(value):
    if value not in ("Floral", "Supply"):
        raise ValueError("Select Floral or Supply.")
    return value


def rates(value):
    return {key: decimal(obj(value).get(key), 1000 if key == "labor" else 100) for key in DEFAULTS}


def component(raw):
    return {"name": text(obj(raw).get("name"), 240, True), "type": kind(raw.get("type")),
            "cost_for_all": decimal(raw.get("cost_for_all", "0")),
            "variations": [{"label": text(v.get("label"), 240),
                            "description": text(v.get("description", ""), 4000),
                            "cost": decimal(v.get("cost"))} for v in rows(raw.get("variations"), 500)]}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def revision(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def catalog(db):
    if exists(db, "proposal_components"):
        row = db.execute("SELECT data FROM proposal_components WHERE id=1").fetchone()
        if row:
            return json.loads(row[0])
    return {"components": [], "rates": DEFAULTS}


def merge_preview(data, package):
    if obj(package).get("format") != FORMAT:
        raise ValueError("Choose a FlowerShop proposal components JSON file.")
    shop = text(package.get("shop"), 240, True)
    incoming = [component(c) for c in rows(package.get("components"), 10000)]
    # A name can refer to multiple records. Preserve multiplicity on repeat imports.
    existing = Counter(revision(component(c)) for c in data["components"])
    names = {(c["type"], c["name"].strip().casefold()) for c in data["components"]}
    new, overlaps = [], []
    for c in incoming:
        key = revision(c)
        if existing[key]:
            existing[key] -= 1
            continue
        name = (c["type"], c["name"].strip().casefold())
        if name in names:
            overlaps.append(c["name"])
        names.add(name)
        new.append(c)
    return new, {"shop": shop, "add": len(new), "unchanged": len(incoming)-len(new),
                 "variations": sum(len(c["variations"]) for c in new), "overlaps": overlaps}


def change(data, body):
    action = body.get("action")
    entries = data["components"]
    if action in ("preview", "import"):
        new, summary = merge_preview(data, body.get("package"))
        if action == "preview":
            return summary
        if body.get("confirmed") is not True:
            raise ValueError("Confirm the source shop and preview counts first.")
        entries.extend(dict(c, id=uuid.uuid4().hex) for c in new)
    elif action == "rates":
        data["rates"] = rates(body.get("rates"))
    elif action == "add":
        entries.append(dict(component(body.get("component")), id=uuid.uuid4().hex))
    elif action in ("edit", "remove"):
        index = next((i for i, c in enumerate(entries) if c["id"] == body.get("id")), None)
        if index is None:
            raise ValueError("Component not found.")
        if action == "remove":
            entries.pop(index)
        else:
            entries[index] = dict(component(body.get("component")), id=body["id"])
    else:
        raise ValueError("Choose a catalog action.")
    if len(entries) > 10000 or len(encode(data).encode()) > 6000000:
        raise ValueError("The catalog is too large. No changes were saved.")


def recipe(value):
    if value is None:
        return None
    lines = []
    for line in rows(obj(value).get("lines"), 250, 0):
        lines.append({"type": kind(line.get("type")), "name": text(line.get("name"), 240, True),
                      "label": text(line.get("label"), 240), "description": text(line.get("description", ""), 4000),
                      "key": text(line.get("key"), 100, True), "qty": decimal(line.get("qty"), 9999, True),
                      "cost": decimal(line.get("cost"))})
    return {"lines": lines, "notes": text(value.get("notes", ""), 8000), "rates": rates(value.get("rates"))}


def save_recipe(db, iid, value):
    db.execute(RECIPES)
    if value is None:
        db.execute("DELETE FROM proposal_item_recipes WHERE item_id=?", (iid,))
    else:
        db.execute("INSERT INTO proposal_item_recipes VALUES (?,?) ON CONFLICT(item_id) DO UPDATE SET data=excluded.data",
                   (iid, encode(value)))


def attach(db, pid, items):
    if not exists(db, "proposal_item_recipes"):
        return
    stored = dict(db.execute("SELECT r.item_id,r.data FROM proposal_item_recipes r JOIN proposal_items i "
                             "ON i.id=r.item_id WHERE i.proposal_id=?", (pid,)))
    for item in items:
        if item["id"] in stored:
            item["recipe"] = json.loads(stored[item["id"]])


def shopping_list(items):
    totals = defaultdict(Decimal)
    for item in items:
        for row in (item.get("recipe") or {}).get("lines", []):
            key = (row["type"], row["name"], row["label"], row["description"], row["key"])
            totals[key] += Decimal(str(item["qty"])) * Decimal(row["qty"])
    return [f"{kind} · {name} — {label or '(unlabeled)'}{(' · ' + desc) if desc else ''} × {qty.normalize():f}"
            for (kind, name, label, desc, _), qty in sorted(totals.items())]
