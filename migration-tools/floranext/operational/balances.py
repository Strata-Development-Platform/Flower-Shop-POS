"""Source-balance reconciliation policy for the operational importer.

Default policy = ``source_balance_snapshot`` (the same policy the proven King
William cut-over used): the source's per-account outstanding control is
authoritative.  The importer therefore:

  * reviews every imported house-account invoice at its own paid state (paid
    invoices review to zero so they never inflate the account balance),
  * creates one synthetic opening-balance invoice per account that still owes
    money, carrying the source's gross due, so the ledger's per-account open
    balance equals the source control exactly,
  * records store credit as ``store_credit_entries`` (negative balance),
  * records imported late fees in the sanctioned snapshot tables when the
    source exposes them separately.

It reuses the application's own ``financials.OrderLedger`` /
``receivables.Receivables`` so the saved review evidence hashes match the
running POS exactly (no re-verification queue on first login).
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .core import OpError, now, require

REPO_ROOT = Path(__file__).resolve().parents[3]


def _app():
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from app import financials, receivables  # noqa: WPS433 (runtime import)
    return financials, receivables


def ensure_anchors(db):
    """Create the minimum location/staff rows store credit needs (idempotent)."""
    db.execute("""CREATE TABLE IF NOT EXISTS locations (
        id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
        settings TEXT NOT NULL DEFAULT '{}')""")
    db.execute("""CREATE TABLE IF NOT EXISTS registers (
        id INTEGER PRIMARY KEY, location_id INTEGER NOT NULL REFERENCES locations(id),
        name TEXT NOT NULL, settings TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1,
        UNIQUE(location_id,name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS staff_accounts (
        id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        name TEXT NOT NULL, email TEXT COLLATE NOCASE, password_hash TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        must_change_password INTEGER NOT NULL DEFAULT 0 CHECK(must_change_password IN (0,1)),
        company_role TEXT CHECK(company_role IN ('owner','admin','bookkeeper')))""")
    if not db.execute("SELECT 1 FROM locations WHERE id=1").fetchone():
        db.execute("INSERT INTO locations(id,code,name,active,settings) VALUES (1,'main','Main',1,'{}')")
    if not db.execute("SELECT 1 FROM staff_accounts WHERE id=1").fetchone():
        db.execute("INSERT INTO staff_accounts(id,username,name,password_hash,active,company_role)"
                   " VALUES (1,'import','Import','!',1,'owner')")


def _report(db):
    financials, receivables = _app()
    ledger = financials.OrderLedger(db)
    return financials, receivables, receivables.Receivables(db, ledger)


def _review_evidence(report, entity_id):
    invoice = report.invoice(entity_id)
    require(invoice is not None, f"Invoice not recognised in the ledger: {entity_id}")
    return invoice["evidence"], invoice.get("invoice_total") or 0


def _reserved_entity(db, base):
    while db.execute("SELECT 1 FROM orders WHERE entity_id=?", (base,)).fetchone():
        base += 1
    return base


def apply_snapshot(db, accounts, cfg, as_of, *, entity_base=9000000, opening_label="Opening balance",
                   payment_method="house_account"):
    """Create opening-balance invoices and review every imported house invoice."""
    financials, receivables, report = _report(db)
    db.execute("BEGIN IMMEDIATE")
    order_cols = {row[1] for row in db.execute('PRAGMA table_info("orders")')}
    item_cols = {row[1] for row in db.execute('PRAGMA table_info("order_items")')}
    created = 0
    reused = 0
    next_eid = entity_base
    source_value = cfg["source_value"]

    def insert_row(table, cols, values):
        keys = [key for key in values if key in cols]
        db.execute("INSERT INTO " + table + " (" + ", ".join(keys) + ") VALUES ("
                   + ", ".join("?" for _ in keys) + ")", [values[key] for key in keys])

    for account in accounts:
        customer_id = int(account["account_id"])
        if db.execute("SELECT 1 FROM customers WHERE customer_id=?", (customer_id,)).fetchone() is None:
            continue
        gross_due = round(account["due"], 2)
        if gross_due <= 0:
            continue
        existing = db.execute(
            "SELECT o.entity_id FROM orders o WHERE o.customer_id=? AND o.source=?"
            " AND EXISTS (SELECT 1 FROM order_items i WHERE i.entity_id=o.entity_id AND i.source='opening')"
            " LIMIT 1", (customer_id, source_value)).fetchone()
        if existing:
            eid = int(existing[0])
            db.execute("UPDATE orders SET grand_total=?, base_grand_total=?, subtotal=?, channel_suffix='HA'"
                       " WHERE entity_id=?", (gross_due, gross_due, gross_due, eid))
            db.execute("UPDATE order_items SET price=?, subtotal=?, row_total=? WHERE entity_id=? AND source='opening'",
                       (gross_due, gross_due, gross_due, eid))
            reused += 1
        else:
            next_eid = _reserved_entity(db, next_eid)
            name = db.execute("SELECT name FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
            eid = next_eid
            next_eid += 1
            insert_row("orders", order_cols, {
                "entity_id": eid, "increment_id": f"{eid}-HA", "channel_suffix": "HA",
                "status": "processing", "detail_status": "Order Received",
                "created_at": f"{as_of} 00:00:00", "delivery_date": as_of,
                "customer_id": customer_id, "customer_name": name[0] if name else None,
                "payment_method": payment_method, "grand_total": gross_due,
                "base_grand_total": gross_due, "total_paid": 0, "subtotal": gross_due,
                "source": source_value, "is_draft": 0, "house_account_due_date": as_of,
            })
            db.execute("DELETE FROM order_items WHERE entity_id=?", (eid,))
            insert_row("order_items", item_cols, {
                "entity_id": eid, "line_no": 1, "name": opening_label, "qty": 1,
                "price": gross_due, "subtotal": gross_due, "row_total": gross_due,
                "source": "opening",
            })
            created += 1
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='imported_order_ids'").fetchone():
            db.execute("INSERT INTO imported_order_ids(entity_id,source_id) VALUES (?,?) "
                       "ON CONFLICT(entity_id) DO UPDATE SET source_id=excluded.source_id",
                       (eid, eid))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='customer_order_links'").fetchone():
            db.execute("INSERT INTO customer_order_links(entity_id,customer_id) VALUES (?,?) "
                       "ON CONFLICT(entity_id) DO UPDATE SET customer_id=excluded.customer_id",
                       (eid, customer_id))
    db.execute("COMMIT")
    note = f"Imported opening balances, verified {as_of}"
    at = now()
    reviewed = 0
    report = _report(db)[2]
    for entity_id, entry in report.ledger.entries.items():
        if not (entry.get("included") and entry.get("house") and entry.get("kind") == "Invoice"):
            continue
        invoice = report.invoice(entity_id)
        if invoice is None:
            continue
        evidence = invoice["evidence"]
        balance = 0
        if entity_id >= entity_base and invoice["account_key"]:
            target = db.execute("SELECT grand_total FROM orders WHERE entity_id=?", (entity_id,)).fetchone()
            if target and target[0] is not None:
                balance = int(round(float(target[0]) * 100))
        receivables.save_review(db, entity_id, balance, evidence, note, at, actor="import")
        reviewed += 1
    return {"opening_invoices": created, "reused_invoices": reused, "reviewed": reviewed}


def store_credit(db, credits, as_of, *, method="import"):
    """Write signed store-credit controls (positive cents reduce the net balance)."""
    inserted = 0
    for record in credits:
        cents = int(round(float(record["credit"]) * 100))
        if cents == 0:
            continue
        customer_id = int(record["account_id"])
        db.execute("INSERT INTO store_credit_entries(customer_id,source_key,entity_id,reference,cents,method,"
                   "check_number,location_id,staff_id,register_id,posted_at) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO NOTHING",
                   (customer_id, f"floranext:credit:{customer_id}", None, "Opening credit",
                    cents, method, None, 1, 1, None, f"{as_of}T00:00:00+00:00"))
        inserted += 1
    return inserted


def late_fee_snapshot(db, fees, as_of):
    """Write the sanctioned imported late-fee snapshot when the source lists fees."""
    financials, receivables = _app()
    grouped = {}
    for record in fees:
        customer_id = int(record["customer_id"])
        cents = int(round(float(record["remaining"]) * 100))
        if cents <= 0:
            continue
        grouped[(f"customer:{customer_id}", record["charge_date"])] = cents
    if not grouped:
        return 0
    return receivables.save_late_fee_snapshot(db, as_of, grouped)


def verify_balances(db, accounts):
    """Compare per-account due/credit controls against the live POS ledger.

    Returns an exception list; empty means exact parity (zero tolerance).
    """
    financials, receivables = _app()
    ledger = financials.OrderLedger(db)
    report = receivables.Receivables(db, ledger)
    open_accounts, review = report.open_accounts()
    target = {}
    for row in open_accounts:
        key = row["account_key"]
        cid = key.split(":", 1)[1] if ":" in key else key
        target[int(cid)] = {"due_cents": int(round(float(row["open_balance"]))),
                            "fees_cents": int(round(float(row["late_fees"])))}
    credits = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='store_credit_entries'").fetchone():
        for cid, total in db.execute("SELECT customer_id, coalesce(sum(cents),0) FROM store_credit_entries GROUP BY customer_id"):
            credits[int(cid)] = int(total)
    exceptions = []
    for invoice in review:
        exceptions.append({"account_id": str(invoice.get("account_key")), "field": "review_reason",
                           "source": int(round(float(invoice.get("open_balance") or 0))),
                           "target": invoice.get("review_reason")})
    for account in accounts:
        cid = int(account["account_id"])
        want_due = int(round(float(account["due"]) * 100))
        want_credit = int(round(float(account["credit"]) * 100))
        got = target.get(cid, {"due_cents": 0, "fees_cents": 0})
        got_credit = credits.get(cid, 0)
        if got["due_cents"] != want_due:
            exceptions.append({"account_id": str(cid), "field": "due_minor",
                               "source": want_due, "target": got["due_cents"]})
        if got_credit != want_credit:
            exceptions.append({"account_id": str(cid), "field": "credit_minor",
                               "source": want_credit, "target": got_credit})
    return {"accounts": len(accounts), "exceptions": exceptions,
            "review_invoices": len(review), "target_accounts": len(target),
            "source_total_due": sum(int(round(float(a["due"]) * 100)) for a in accounts),
            "source_total_credit": sum(int(round(float(a["credit"]) * 100)) for a in accounts),
            "target_total_due": sum(v["due_cents"] for v in target.values()),
            "target_total_credit": sum(credits.values())}
