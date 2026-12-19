"""Durable ownership and change detection. Save receipts in the same transaction as POS rows."""

import json

from .core import require, sha256_text, table_exists


def digest(value):
    return sha256_text(json.dumps(value, sort_keys=True, default=str))


def initialize(db, tenant, instance):
    db.execute("""CREATE TABLE IF NOT EXISTS fn_import_origin(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), tenant TEXT, instance TEXT)""")
    db.execute("INSERT OR IGNORE INTO fn_import_origin VALUES(1,?,?)", (tenant, instance))
    check_origin(db, tenant, instance)
    for table, column in (
        ("imported_order_ids", "source_id"),
        ("addresses", "owner_id"),
        ("report_sales", "data"),
        ("report_sales_tax", "data"),
    ):
        db.execute(f"CREATE INDEX IF NOT EXISTS fn_lookup_{table} ON {table}({column})")
    db.execute("""CREATE TABLE IF NOT EXISTS fn_import_receipts(
        area TEXT, identity TEXT, input_hash TEXT, target_hash TEXT, target TEXT,
        PRIMARY KEY(area,identity))""")
    db.execute("CREATE INDEX IF NOT EXISTS fn_receipt_targets ON fn_import_receipts(area,target)")


def check_origin(db, tenant, instance):
    require(table_exists(db, "fn_import_origin"), "No operational import receipts.")
    row = db.execute("SELECT tenant,instance FROM fn_import_origin").fetchone()
    require(row and tuple(row) == (tenant, instance), "Destination belongs to another source.")


def rows(db, table, where, *params):
    return [tuple(r) for r in db.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY rowid", params)]


def snapshot(db, area, target):
    if target is None:
        return []
    if area in ("storefront", "proposals"):
        from . import content

        return content.draft_snapshot(db) if area == "storefront" else content.proposal_snapshot(db, target)
    if area == "order_notes":
        return rows(db, "notes", "entity_id=? AND source='floranext-import'", target)
    if area == "controls":
        return [target]
    if area == "activity":
        return rows(db, "imported_payment_snapshot", "1") + rows(db, "imported_payment_activity", "1")
    if area == "fees":
        return rows(db, "imported_late_fee_snapshot", "1") + rows(db, "imported_late_fees", "1")
    if area == "customers":
        return (
            rows(db, "customers", "customer_id=?", target)
            + rows(db, "addresses", "owner_kind='customer' AND owner_id=?", target)
            + rows(db, "imported_customer_ids", "source_id=? OR customer_id=?", target, target)
        )
    if area in ("orders", "opening"):
        return (
            rows(db, "orders", "entity_id=?", target)
            + rows(db, "addresses", "owner_kind='order' AND owner_id=?", target)
            + rows(db, "order_items", "entity_id=?", target)
            + (rows(db, "imported_order_cards", "entity_id=?", target)
               if table_exists(db, "imported_order_cards") else [])
            + rows(db, "imported_order_ids", "entity_id=? OR source_id=?", target, target)
            + rows(db, "customer_order_links", "entity_id=?", target)
        )
    if area == "reports":
        sale, tax = json.loads(target)
        return rows(db, "report_sales", "rowid=?", sale) + rows(db, "report_sales_tax", "rowid=?", tax)
    table, key = {
        "catalog": ("catalog", "sku"),
        "payments": ("payments", "id"),
        "reviews": ("receivable_reviews", "entity_id"),
        "credits": ("store_credit_entries", "source_key"),
        "delivery_zip": ("delivery_charge_zip", "pk"),
        "proposals": ("proposals", "entity_id"),
        "billing": ("billing_invoices", "number"),
        "feedback": ("feedback_messages", "rowid"),
        "galleries": ("galleries", "rowid"),
    }[area]
    return rows(db, table, key + "=?", target)


def receipt(db, area, identity):
    return db.execute(
        "SELECT * FROM fn_import_receipts WHERE area=? AND identity=?", (area, str(identity))
    ).fetchone()


def guard(db, area, identity, target):
    prior = receipt(db, area, identity)
    if prior:
        require(
            prior["target_hash"] == digest(snapshot(db, area, prior["target"])),
            f"{area} changed locally or disappeared. Resolve the conflict before importing.",
        )
    elif area == "reports" and isinstance(target, dict):
        require(receipt(db, "reports", digest(target["payload"])), "Missing original report occurrence.")
    elif area == "reports":
        for table in ("report_sales", "report_sales_tax"):
            require(
                not db.execute(f"SELECT 1 FROM {table} WHERE data=?", (target,)).fetchone(),
                "Unmapped existing sales report row.",
            )
    else:
        require(not snapshot(db, area, target), f"Unmapped existing {area} identity. Refusing overwrite.")
    return prior


def save(db, area, identity, record, target):
    current = snapshot(db, area, target)
    require(current, f"Missing destination {area} after write.")
    db.execute(
        "INSERT OR REPLACE INTO fn_import_receipts VALUES(?,?,?,?,?)",
        (area, str(identity), digest(record), digest(current), target),
    )


def matches(db, area, identity, record):
    prior = receipt(db, area, identity)
    return bool(
        prior
        and prior["input_hash"] == digest(record)
        and prior["target_hash"] == digest(snapshot(db, area, prior["target"]))
    )
