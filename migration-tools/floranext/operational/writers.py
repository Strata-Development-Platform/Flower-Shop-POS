"""Idempotent writers into the operational POS tables (stdlib only).

Every writer:
  * filters its rows to columns the live schema actually has (`table_columns`),
  * upserts by the POS primary identity (never by name or amount),
  * records a durable crosswalk so a re-run updates the same rows,
  * returns (inserted, updated, unchanged) counts for batch receipts.

Source rows are authoritative (``source`` column), so archive-owned child rows
(``order_items``/``payments``) are replaced only for the order being written;
shop-added rows survive.
"""

from __future__ import annotations

from . import ownership as own
from .core import card_display, require, table_columns, table_exists, upsert


def _filtered(db, table, values):
    """Keep only values whose column exists on the live schema."""
    cols = table_columns(db, table)
    row = {key: value for key, value in values.items() if key in cols}
    require(bool(row), f"The {table} table has none of the mapped columns.")
    return row


def _was_present(db, table, key_cols, values):
    clauses = " AND ".join(f'"{col}"=?' for col in key_cols)
    params = [values[col] for col in key_cols]
    return db.execute(f'SELECT 1 FROM "{table}" WHERE {clauses} LIMIT 1', params).fetchone() is not None


def _record_change(db, table, key_cols, values):
    present = _was_present(db, table, key_cols, values)
    filtered = _filtered(db, table, values)
    upsert(db, table, {k: v for k, v in filtered.items() if v is not None}, key_cols)
    return "updated" if present else "inserted"


def write_customers(db, records, cfg, progress=None):
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    source_value = cfg["source_value"]
    for record in records:
        values = {**record, "source": source_value}
        values.pop("addresses", None)
        require(
            not any(
                values.get(field) and field not in table_columns(db, "customers")
                for field in ("attention", "phone_cell", "phone_home")
            ),
            "Upgrade the POS customer schema before importing contact fields.",
        )
        action = _record_change(db, "customers", ["customer_id"], values)
        counts[action] += 1
        if tables_have(db, "imported_customer_ids"):
            _record_change(
                db,
                "imported_customer_ids",
                ["source_id"],
                {"source_id": record["customer_id"], "customer_id": record["customer_id"]},
            )
        for address in record.get("addresses", ()):
            db.execute(
                "DELETE FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind=?",
                (str(record["customer_id"]), address["kind"]),
            )
            db.execute(
                "INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip)"
                " VALUES ('customer',?,?,?,?,?,?,?)",
                (
                    str(record["customer_id"]),
                    address["kind"],
                    address.get("raw"),
                    address.get("street"),
                    address.get("city"),
                    address.get("state"),
                    address.get("zip"),
                ),
            )
        if progress:
            progress.put(
                "customers",
                record["customer_id"],
                target_id=str(record["customer_id"]),
                state="inserted" if action == "inserted" else "updated",
            )
    return counts


def write_catalog(db, records, cfg, progress=None):
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    for record in records:
        values = dict(record)
        require(values.get("sku"), "A catalog row needs a stable SKU.")
        require(
            not values.get("disabled") or "disabled" in table_columns(db, "catalog"),
            "Upgrade the POS catalog schema before importing disabled items.",
        )
        if values.get("disabled") is None:
            values.pop("disabled", None)
        action = _record_change(db, "catalog", ["sku"], values)
        counts[action] += 1
        if progress:
            progress.put(
                "catalog",
                values["sku"],
                target_id=values["sku"],
                state="inserted" if action == "inserted" else "updated",
            )
    return counts


def tables_have(db, table):
    return table_exists(db, table)


def write_orders(db, records, cfg, progress=None):
    counts = {"inserted": 0, "updated": 0, "unchanged": 0, "items": 0}
    source_value = cfg["source_value"]
    for record in records:
        values = dict(record)
        notes = values.pop("notes", [])
        items = values.pop("items", [])
        card = values.pop("imported_card", None)
        values.pop("card_review", None)
        addresses = values.pop("addresses", [])
        values.pop("report", None)
        values.pop("base", None)
        values["source"] = source_value
        action = _record_change(db, "orders", ["entity_id"], values)
        if card:
            require(card_display().save_imported(db, record["entity_id"], card),
                    "Conflicting historical card details. Review the source order.")
        counts[action] += 1
        if table_exists(db, "imported_order_numbers") and record.get("increment_id"):
            # Historical reference: the original Floranext order number is kept
            # verbatim, even when two orders legitimately share it.
            db.execute(
                "INSERT INTO imported_order_numbers(entity_id,source_order_number,source_entity_id)"
                " VALUES (?,?,?) ON CONFLICT(entity_id) DO NOTHING",
                (record["entity_id"], str(record["increment_id"]), record["entity_id"]),
            )
        for address in addresses:
            db.execute(
                "DELETE FROM addresses WHERE owner_kind='order' AND owner_id=? AND kind=?",
                (str(record["entity_id"]), address["kind"]),
            )
            db.execute(
                "INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip)"
                " VALUES ('order',?,?,?,?,?,?,?)",
                (
                    str(record["entity_id"]),
                    address["kind"],
                    address.get("raw"),
                    address.get("street"),
                    address.get("city"),
                    address.get("state"),
                    address.get("zip"),
                ),
            )
        if notes:
            eid = record["entity_id"]
            own.guard(db, "order_notes", eid, eid)
            existing = [
                tuple(r)
                for r in db.execute(
                    "SELECT ts,kind,text FROM notes WHERE entity_id=? AND source='floranext-import' ORDER BY id",
                    (eid,),
                )
            ]
            incoming = [(n["ts"], n["kind"], n["text"]) for n in notes]
            from collections import Counter

            counts_before = Counter(existing)
            require(
                not (counts_before - Counter(incoming)),
                "Previously imported order notes changed. Reconcile first.",
            )
            for ts, kind, body in incoming:
                if counts_before[ts, kind, body]:
                    counts_before[ts, kind, body] -= 1
                    continue
                db.execute(
                    "INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES(?,?,?,?, 'import','floranext-import')",
                    (eid, ts, kind, body),
                )
            own.save(db, "order_notes", eid, notes, eid)
        if items:
            existing = {
                row[0]
                for row in db.execute(
                    "SELECT line_no FROM order_items WHERE entity_id=? AND source=?",
                    (record["entity_id"], source_value),
                )
            }
            incoming = {item["line_no"] for item in items}
            require(
                len(incoming) == len(items) and existing <= incoming,
                "Missing or duplicate order line. Reconcile the item list.",
            )
            for item in items:
                values = _filtered(
                    db, "order_items", {**item, "entity_id": record["entity_id"], "source": source_value}
                )
                if item["line_no"] in existing:
                    fields = [key for key in values if key not in ("entity_id", "line_no", "source")]
                    db.execute(
                        "UPDATE order_items SET "
                        + ",".join(k + "=?" for k in fields)
                        + " WHERE entity_id=? AND line_no=? AND source=?",
                        [*(values[k] for k in fields), record["entity_id"], item["line_no"], source_value],
                    )
                else:
                    db.execute(
                        "INSERT INTO order_items ("
                        + ",".join(values)
                        + ") VALUES ("
                        + ",".join("?" for _ in values)
                        + ")",
                        list(values.values()),
                    )
                counts["items"] += 1
        if tables_have(db, "imported_order_ids"):
            _record_change(
                db,
                "imported_order_ids",
                ["entity_id"],
                {"entity_id": record["entity_id"], "source_id": record["entity_id"]},
            )
        if not record.get("customer_id") and tables_have(db, "customer_order_links"):
            require(
                not db.execute(
                    "SELECT 1 FROM customer_order_links WHERE entity_id=?", (record["entity_id"],)
                ).fetchone(),
                "Existing customer link would become ambiguous.",
            )
        if record.get("customer_id") and tables_have(db, "customer_order_links"):
            _record_change(
                db,
                "customer_order_links",
                ["entity_id"],
                {"entity_id": record["entity_id"], "customer_id": record["customer_id"]},
            )
        if progress:
            progress.put(
                "orders",
                record["entity_id"],
                parent_source_id=record.get("customer_id"),
                target_id=str(record["entity_id"]),
                state="inserted" if action == "inserted" else "updated",
                evidence=record.get("channel_suffix"),
            )
    return counts


def write_payments(db, records, cfg, progress=None):
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    source_value = cfg["source_value"]
    for record in records:
        eid = record["entity_id"]
        values = {
            "entity_id": eid,
            "method": record["method"],
            "amount": record["amount"],
            "raw": record["raw"],
            "source": source_value,
            "paid_at": record["business_date"],
        }
        filtered = _filtered(db, "payments", values)
        cols = list(filtered)
        db.execute(
            "INSERT INTO payments (" + ", ".join(cols) + ") VALUES (" + ", ".join("?" for _ in cols) + ")",
            [filtered[c] for c in cols],
        )
        counts["inserted"] += 1
        if progress:
            progress.put(
                "payments", record["source_key"], parent_source_id=eid, target_id=str(eid), state="inserted"
            )
    return counts


def write_report(db, record):
    """The engine owns occurrence identity and calls this only for new rows."""
    payload = record["payload"] if isinstance(record, dict) else record
    return [
        db.execute(f"INSERT INTO {table}(data) VALUES (?)", (payload,)).lastrowid
        for table in ("report_sales", "report_sales_tax")
    ]


def write_delivery_zip(db, records, cfg, progress=None):
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    for record in records:
        values = {**record, "source": "floranext"}
        action = _record_change(db, "delivery_charge_zip", ["pk"], values)
        counts[action] += 1
    return counts


def write_feedback(db, records, cfg, progress=None):
    inserted = 0
    unchanged = 0
    for record in records:
        values = {**record, "source": "floranext"}
        exists = db.execute(
            "SELECT 1 FROM feedback_messages WHERE source='floranext' AND message IS ? "
            "AND coalesce(created_at,'')=coalesce(?,'') AND coalesce(customer_name,'')=coalesce(?,'') LIMIT 1",
            (values.get("message"), values.get("created_at"), values.get("customer_name")),
        ).fetchone()
        if exists:
            unchanged += 1
            continue
        db.execute(
            "INSERT INTO feedback_messages(customer_name,customer_email,message,status,source,created_at)"
            " VALUES (?,?,?,?,?,?)",
            (
                values.get("customer_name"),
                None,
                values.get("message"),
                values.get("status"),
                values["source"],
                values.get("created_at"),
            ),
        )
        inserted += 1
    return {"inserted": inserted, "updated": 0, "unchanged": unchanged}


def write_galleries(db, records, cfg, progress=None):
    counts = 0
    for record in records:
        db.execute(
            "INSERT OR IGNORE INTO galleries(name,description,status,source,created_at) VALUES (?,?,?,?,?)",
            (record["name"], record.get("description"), "active", "floranext", record.get("created_at")),
        )
        require(db.execute("SELECT changes()").fetchone()[0] == 1, "Gallery collision.")
        counts += 1
    return {"inserted": counts, "updated": 0, "unchanged": 0}


def write_proposals(db, records, cfg, progress=None):
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    for record in records:
        if record.get("entity_id") is None:
            continue
        values = {key: value for key, value in record.items() if key != "raw"}
        values["source"] = "floranext"
        action = _record_change(db, "proposals", ["entity_id"], values)
        counts[action] += 1
    return counts


def write_billing(db, records, cfg, progress=None):
    inserted = 0
    for record in records:
        db.execute(
            "INSERT INTO billing_invoices(number,date,description,status,currency,subtotal,tax,total,"
            "amount_paid,amount_refunded,amount_due,closed,customer_account,lines,raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                record["number"],
                record["date"],
                record["description"],
                record["status"],
                record["currency"],
                record["subtotal"],
                record["tax"],
                record["total"],
                record["amount_paid"],
                record["amount_refunded"],
                record["amount_due"],
                record["closed"],
                record["customer_account"],
                None,
                record["raw"],
            ),
        )
        inserted += 1
    return {"inserted": inserted, "updated": 0, "unchanged": 0}
