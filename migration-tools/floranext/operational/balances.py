"""Reconcile source-owned invoices and credits inside the caller's transaction."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import ownership as own
from .core import now, require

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
        db.execute(
            "INSERT INTO staff_accounts(id,username,name,password_hash,active,company_role)"
            " VALUES (1,'import','Import','!',0,NULL)"
        )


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


def cents(value):
    return round(value * 100)


def positions(db, accounts, invoices, fallback, audit=None):
    """Only mapped, imported house invoices can receive a source review."""
    controls = {a["account_id"]: a for a in accounts}
    for cid in controls:
        own.guard(db, "customers", cid, cid)
        require(own.receipt(db, "customers", cid), "Account needs an imported customer mapping.")
    report = _report(db)[2]
    eligible = {}
    refs = {}
    for row in db.execute("""SELECT o.entity_id,o.customer_id,o.increment_id,o.grand_total
        FROM orders o JOIN fn_import_receipts r ON r.area='orders' AND r.target=CAST(o.entity_id AS TEXT)"""):
        eid, cid, ref, total = row
        entry = report.ledger.entries.get(eid, {})
        if not (entry.get("included") and entry.get("house") and entry.get("kind") == "Invoice"):
            continue
        if cid not in controls:
            # Original importer behaviour: a house invoice whose account is not in
            # the source control is treated as settled (zero), never fatal.
            if audit is not None:
                audit["assumed_zero_accounts"].append(cid)
            controls[cid] = {"account_id": cid, "due": 0.0, "credit": 0.0, "fees": 0.0}
        own.guard(db, "orders", eid, eid)
        eligible[eid] = (cid, total)
        refs.setdefault(ref, []).append(eid)
    remaining = {}
    for invoice in invoices:
        ids = [candidate for candidate in refs.get(invoice["reference"], []) if candidate not in remaining]
        ids = [
            eid
            for eid in ids
            if invoice.get("entity_id") in (None, eid) and invoice["customer_id"] in (None, eligible[eid][0])
        ]
        require(ids, "Missing, duplicate or mismatched invoice remainder.")
        if len(ids) > 1 and audit is not None:
            audit["ambiguous_invoices"].append(
                {"reference": invoice["reference"], "candidates": ids, "selected": ids[0]}
            )
        eid = ids[0]
        cid, total = eligible[eid]
        require(invoice["customer_id"] in (None, cid), "Invoice belongs to another account.")
        value = cents(invoice["remaining"])
        require(total is not None and value <= cents(total), "Invoice remainder exceeds total.")
        remaining[eid] = value
    if invoices or not fallback:
        require(
            set(remaining) == set(eligible),
            "Supply every imported house invoice remainder, including paid invoices at zero.",
        )
    openings = {}
    allocated = dict.fromkeys(controls, 0)
    for eid, (cid, _) in eligible.items():
        allocated[cid] += remaining.get(eid, 0)
    for cid, account in controls.items():
        difference = cents(account["due"]) - cents(account["fees"]) - allocated[cid]
        require(
            difference == 0 or (fallback and not invoices and difference > 0),
            "Invoice remaining amounts must equal source due. Supply invoice-remaining.csv or explicitly select account totals.",
        )
        openings[cid] = difference
    return {eid: remaining.get(eid, 0) for eid in eligible}, openings


def apply_snapshot(
    db,
    accounts,
    cfg,
    as_of,
    *,
    invoices,
    fallback,
    entity_base=9000000,
    opening_label="Opening balance",
    payment_method="house_account",
):
    _financials, receivables, _ = _report(db)
    desired, openings = positions(db, accounts, invoices, fallback)
    order_cols = {row[1] for row in db.execute('PRAGMA table_info("orders")')}
    item_cols = {row[1] for row in db.execute('PRAGMA table_info("order_items")')}
    created = 0
    reused = 0
    next_eid = entity_base
    source_value = cfg["source_value"]

    def insert_row(table, cols, values):
        keys = [key for key in values if key in cols]
        db.execute(
            "INSERT INTO "
            + table
            + " ("
            + ", ".join(keys)
            + ") VALUES ("
            + ", ".join("?" for _ in keys)
            + ")",
            [values[key] for key in keys],
        )

    for account in accounts:
        customer_id = int(account["account_id"])
        gross_due = openings[customer_id] / 100
        existing = own.guard(db, "opening", customer_id, None)
        if existing is None and gross_due == 0:
            continue
        if existing:
            eid = int(existing["target"])
            db.execute(
                "UPDATE orders SET grand_total=?, base_grand_total=?, subtotal=?, channel_suffix='HA'"
                " WHERE entity_id=?",
                (gross_due, gross_due, gross_due, eid),
            )
            db.execute(
                "UPDATE order_items SET price=?, subtotal=?, row_total=? WHERE entity_id=? AND source='opening'",
                (gross_due, gross_due, gross_due, eid),
            )
            reused += 1
        else:
            next_eid = _reserved_entity(db, next_eid)
            name = db.execute("SELECT name FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
            eid = next_eid
            next_eid += 1
            insert_row(
                "orders",
                order_cols,
                {
                    "entity_id": eid,
                    "increment_id": f"{eid}-HA",
                    "channel_suffix": "HA",
                    "status": "processing",
                    "detail_status": "Order Received",
                    "created_at": f"{as_of} 00:00:00",
                    "delivery_date": as_of,
                    "customer_id": customer_id,
                    "customer_name": name[0] if name else None,
                    "payment_method": payment_method,
                    "grand_total": gross_due,
                    "base_grand_total": gross_due,
                    "total_paid": 0,
                    "subtotal": gross_due,
                    "source": source_value,
                    "is_draft": 0,
                    "house_account_due_date": as_of,
                },
            )
            db.execute("DELETE FROM order_items WHERE entity_id=?", (eid,))
            insert_row(
                "order_items",
                item_cols,
                {
                    "entity_id": eid,
                    "line_no": 1,
                    "name": opening_label,
                    "qty": 1,
                    "price": gross_due,
                    "subtotal": gross_due,
                    "row_total": gross_due,
                    "source": "opening",
                },
            )
            created += 1
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='imported_order_ids'").fetchone():
            db.execute(
                "INSERT INTO imported_order_ids(entity_id,source_id) VALUES (?,?) "
                "ON CONFLICT(entity_id) DO UPDATE SET source_id=excluded.source_id",
                (eid, eid),
            )
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='customer_order_links'").fetchone():
            db.execute(
                "INSERT INTO customer_order_links(entity_id,customer_id) VALUES (?,?) "
                "ON CONFLICT(entity_id) DO UPDATE SET customer_id=excluded.customer_id",
                (eid, customer_id),
            )
        own.save(db, "opening", customer_id, openings[customer_id], eid)
        desired[eid] = openings[customer_id]
    report = _report(db)[2]
    for eid, value in desired.items():
        invoice = report.invoice(eid)
        require(invoice is not None or value == 0, "Missing active invoice.")
        prior = own.guard(db, "reviews", eid, eid)
        if invoice is None:
            if prior:
                db.execute("DELETE FROM receivable_reviews WHERE entity_id=?", (eid,))
                db.execute("DELETE FROM fn_import_receipts WHERE area='reviews' AND identity=?", (str(eid),))
            continue
        require(
            not invoice["collected"] and not invoice["written_off"] and not invoice["removal_pending"],
            "Local collections, write-offs or pending removal require reconciliation.",
        )
        evidence = invoice["evidence"]
        payload = [value, evidence]
        if not own.matches(db, "reviews", eid, payload):
            receivables.save_review(
                db, eid, value, evidence, f"Floranext remaining at {as_of}", now(), actor="import"
            )
            own.save(db, "reviews", eid, payload, eid)
    return {"opening_invoices": created, "reused_invoices": reused, "reviewed": len(desired)}


def store_credit(db, credits, as_of, *, method="import"):
    changed = 0
    for record in credits:
        cid = record["account_id"]
        value = cents(record["credit"])
        key = f"floranext:credit:{cid}"
        prior = own.guard(db, "credits", cid, key)
        if not value:
            if prior:
                db.execute("DELETE FROM store_credit_entries WHERE source_key=?", (key,))
                db.execute("DELETE FROM fn_import_receipts WHERE area='credits' AND identity=?", (str(cid),))
                changed += 1
            continue
        if own.matches(db, "credits", cid, value):
            continue
        ensure_anchors(db)
        db.execute(
            "INSERT INTO store_credit_entries(customer_id,source_key,reference,cents,method,"
            "location_id,staff_id,posted_at) VALUES (?,?,?,?,?,1,1,?) "
            "ON CONFLICT(source_key) DO UPDATE SET cents=excluded.cents,posted_at=excluded.posted_at",
            (cid, key, "Opening credit", value, method, f"{as_of}T00:00:00+00:00"),
        )
        own.save(db, "credits", cid, value, key)
        changed += 1
    return changed


def late_fee_snapshot(db, fees, as_of):
    """Write the sanctioned imported late-fee snapshot when the source lists fees."""
    _financials, receivables = _app()
    grouped = {}
    for record in fees:
        customer_id = int(record["customer_id"])
        cents = round(float(record["remaining"]) * 100)
        if cents <= 0:
            continue
        grouped[(f"customer:{customer_id}", record["charge_date"])] = cents
    prior = own.guard(db, "fees", 1, 1)
    if fees or prior:
        receivables.save_late_fee_snapshot(db, as_of, grouped)
        own.save(db, "fees", 1, [as_of, fees], 1)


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
        require(key.startswith("customer:") and cid.isdigit(), "Unmapped target account.")
        target[int(cid)] = {
            "due_cents": round(float(row["open_balance"])),
            "fees_cents": round(float(row["late_fees"])),
        }
    credits = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='store_credit_entries'").fetchone():
        for cid, total in db.execute(
            "SELECT customer_id, coalesce(sum(cents),0) FROM store_credit_entries GROUP BY customer_id"
        ):
            credits[int(cid)] = int(total)
    exceptions = []
    expected = {a["account_id"] for a in accounts}
    mapped = {
        int(row[0])
        for row in db.execute(
            "SELECT identity FROM fn_import_receipts WHERE area='credits' OR area='opening'"
        )
    }
    for cid in mapped - expected:
        exceptions.append({"account_id": str(cid), "field": "missing_previous_account"})
    for cid in (set(target) | {k for k, v in credits.items() if v}) - expected:
        exceptions.append({"account_id": str(cid), "field": "unexpected_target_account"})
    for invoice in review:
        exceptions.append(
            {
                "account_id": str(invoice.get("account_key")),
                "field": "review_reason",
                "source": round(float(invoice.get("open_balance") or 0)),
                "target": invoice.get("review_reason"),
            }
        )
    for account in accounts:
        cid = int(account["account_id"])
        want_due = round(float(account["due"]) * 100)
        want_credit = round(float(account["credit"]) * 100)
        got = target.get(cid, {"due_cents": 0, "fees_cents": 0})
        got_credit = credits.get(cid, 0)
        if account.get("fees") is not None and got["fees_cents"] != cents(account["fees"]):
            exceptions.append({"account_id": str(cid), "field": "late_fees"})
        if got["due_cents"] != want_due:
            exceptions.append(
                {"account_id": str(cid), "field": "due_minor", "source": want_due, "target": got["due_cents"]}
            )
        if got_credit != want_credit:
            exceptions.append(
                {"account_id": str(cid), "field": "credit_minor", "source": want_credit, "target": got_credit}
            )
    return {
        "accounts": len(accounts),
        "exceptions": exceptions,
        "review_invoices": len(review),
        "target_accounts": len(target),
        "source_total_due": sum(round(float(a["due"]) * 100) for a in accounts),
        "source_total_credit": sum(round(float(a["credit"]) * 100) for a in accounts),
        "target_total_due": sum(v["due_cents"] for v in target.values()),
        "target_total_credit": sum(credits.values()),
    }


def payment_snapshot(db, data):
    """Use the POS report importer only for an explicitly complete payment date range."""
    scope = data["activity"]
    prior = own.guard(db, "activity", 1, 1)
    if prior and own.matches(db, "activity", 1, scope):
        return
    financials, _ = _app()
    from app import imported_payments

    raw = [json.loads(row["payload"] if isinstance(row, dict) else row) for row in data["reports"]]
    stats = imported_payments.save_snapshot(
        db, financials.OrderLedger(db), raw, scope["start"], scope["end"], scope["digest"]
    )
    require(
        not any(stats.get(k) for k in ("previous_rows_missing", "duplicate_rows", "unlinked_rows")),
        "Payment activity has missing, duplicate or unlinked rows.",
    )
    expected = sorted(
        (p["entity_id"], p["kind"], cents(p["amount"]))
        for p in data["payments"]
        if p["kind"] in imported_payments.TYPES
    )
    actual = sorted(
        tuple(row) for row in db.execute("SELECT entity_id,kind,amount_cents FROM imported_payment_activity")
    )
    require(expected == actual, "POS payment activity allocations differ from imported receipts.")
    own.save(db, "activity", 1, scope, 1)
