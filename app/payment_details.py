"""Audited, reversible source metadata. Never writes financial records."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import sqlite3

if __package__:
    from . import financials
else:
    import financials


SCHEMA = """CREATE TABLE IF NOT EXISTS payment_detail_repairs (
    repair_key TEXT PRIMARY KEY, payment_id INTEGER NOT NULL REFERENCES payments(id),
    entity_id INTEGER NOT NULL REFERENCES orders(entity_id), report_source_key TEXT NOT NULL,
    business_date TEXT NOT NULL, method TEXT NOT NULL, check_number TEXT,
    source_account_id TEXT NOT NULL, source_event_id TEXT, evidence_sha256 TEXT NOT NULL,
    anchor_sha256 TEXT NOT NULL, reviewed_plan TEXT NOT NULL,
    verified_at TEXT NOT NULL, verified_by TEXT NOT NULL,
    reversed_at TEXT, reversed_by TEXT, active_slot INTEGER DEFAULT 1,
    CHECK ((active_slot IS 1 AND reversed_at IS NULL AND reversed_by IS NULL)
        OR (active_slot IS NULL AND reversed_at IS NOT NULL AND reversed_by IS NOT NULL)),
    UNIQUE(payment_id,active_slot), UNIQUE(report_source_key,active_slot),
    UNIQUE(source_account_id,source_event_id,active_slot)
)"""
FINANCIAL_TABLES = ("orders", "payments", "invoice_collections", "invoice_adjustments",
                    "checkout_refunds", "receivable_reviews", "store_credit_entries", "order_edit_balances",
                    "imported_payment_activity", "imported_payment_snapshot")
MANUAL_REASONS = {
    "Source account/customer link is not verified; account-profile IDs are not customer IDs.",
    "Native receipt ID was not captured; manual source verification is required.",
}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def exists(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone())


def financial_digest(db):
    result = sha256()
    for table in FINANCIAL_TABLES:
        if exists(db, table):
            result.update(table.encode())
            for row in db.execute(f'SELECT * FROM "{table}" ORDER BY rowid'):
                result.update(canonical(dict(row)).encode() + b"\n")
    return result.hexdigest()


def anchor(db, payment_id, report_key):
    payment = db.execute("SELECT * FROM payments WHERE id=?", (payment_id,)).fetchone()
    if not payment or payment["source"] != "archive":
        return None
    order = db.execute("SELECT entity_id,increment_id,customer_id,source FROM orders WHERE entity_id=?",
                       (payment["entity_id"],)).fetchone()
    if not order or order["source"] != "archive" or not exists(db, "imported_payment_activity"):
        return None
    reports = db.execute("SELECT * FROM imported_payment_activity WHERE source_key=?", (report_key,)).fetchall()
    if (len(reports) != 1 or reports[0]["entity_id"] != payment["entity_id"]
            or reports[0]["requires_review"] or reports[0]["kind"] != "House Account Payment"
            or reports[0]["amount_cents"] != financials.cents(payment["amount"])):
        return None
    report = dict(reports[0])
    report.pop("id", None)  # Snapshot row IDs can change; source evidence cannot.
    return digest([dict(order), dict(payment), report])


def prepare(db, evidence, review):
    from src import preview_payment_details as preview
    if len(evidence.get("payments", [])) != 1:
        raise ValueError("Review one source receipt at a time.")
    comparison = preview.compare(db, evidence)
    if len(comparison["results"]) != 1:
        raise ValueError("Review one invoice allocation at a time.")
    row = comparison["results"][0]
    if (not row.get("payment_id") or not row.get("existing_report_source_key")
            or row["status"] not in {"confident_candidate", "needs_review"}
            or set(row["reasons"]) - MANUAL_REASONS):
        raise ValueError("Receipt has unresolved financial or identity conflicts; no metadata repair is allowed.")
    event = evidence["payments"][0]
    if event.get("customer_source_id") and any(reason.startswith("Source account/customer") for reason in row["reasons"]):
        raise ValueError("A supplied source customer ID conflicts with the invoice; reconcile it separately.")
    # Manual review does not fabricate a customer or receipt ID. It verifies an
    # unambiguous source statement containing exactly one receipt and one paid
    # invoice, supported by an existing dated report in this database.
    if (not isinstance(review, dict) or review.get("mode") != "single-receipt-statement"
            or type(review.get("payment_rows")) is not int or review["payment_rows"] != 1
            or type(review.get("paid_invoice_rows")) is not int or review["paid_invoice_rows"] != 1
            or review.get("all_pages_checked") is not True
            or review.get("source_account_id") != event["account_source_id"]
            or review.get("order_reference") != event["allocations"][0]["order_reference"]
            or not isinstance(review.get("note"), str) or not 20 <= len(review["note"].strip()) <= 1000):
        raise ValueError("A complete, explicitly reviewed single-receipt source statement is required.")
    payment_anchor = anchor(db, row["payment_id"], row["existing_report_source_key"])
    if not payment_anchor:
        raise ValueError("The existing source report/payment link is no longer unique.")
    order = db.execute("SELECT total_paid FROM orders WHERE entity_id=?", (row["entity_id"],)).fetchone()
    if financials.cents(order[0]) != row["allocation_cents"]:
        raise ValueError("The invoice payment aggregate does not match this receipt; reconcile it separately.")
    return {"format": "reviewed-payment-details-v1", "evidence": evidence, "review": review,
            "expected_state_sha256": row["expected_state_sha256"], "anchor_sha256": payment_anchor,
            "payment_id": row["payment_id"], "entity_id": row["entity_id"],
            "report_source_key": row["existing_report_source_key"]}


def actor_text(actor):
    if not isinstance(actor, str) or not 1 <= len(actor.strip()) <= 100:
        raise ValueError("Record the operator reviewing this repair.")
    return actor.strip()


def audit(db, key, action, old, new, actor, stamp):
    db.execute("INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new) VALUES(?,?,?,?,?,?,?)",
               (stamp, actor, "payment_detail_repairs", key, action,
                canonical(old) if old is not None else None, canonical(new)))


def apply(db, plan, reviewed_digest, actor, *, authorize=None, before_commit=None):
    actor = actor_text(actor)
    if digest(plan) != reviewed_digest:
        raise ValueError("The reviewed plan changed; regenerate and review it.")
    key = reviewed_digest
    if db.in_transaction:
        raise ValueError("Start the repair on an idle database connection.")
    try:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        db.execute(SCHEMA)
        previous = db.execute("SELECT * FROM payment_detail_repairs WHERE repair_key=?", (key,)).fetchone()
        if previous:
            db.rollback()
            return {"repair_key": key, "status": "already_applied" if previous["active_slot"] else "already_reversed"}
        current = prepare(db, plan["evidence"], plan["review"])
        if current != plan:
            raise ValueError("The invoice, payment or source report changed since review; skip this repair.")
        before = financial_digest(db)
        event = plan["evidence"]["payments"][0]
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.execute("""INSERT INTO payment_detail_repairs
            (repair_key,payment_id,entity_id,report_source_key,business_date,method,check_number,
             source_account_id,source_event_id,evidence_sha256,anchor_sha256,reviewed_plan,verified_at,verified_by)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (
                key, plan["payment_id"], plan["entity_id"], plan["report_source_key"], event["paid_on"],
                event["method"], event.get("check_number"), event["account_source_id"], event.get("source_event_id"),
                digest(plan["evidence"]), plan["anchor_sha256"], canonical(plan), stamp, actor))
        audit(db, key, "apply", None, plan, actor, stamp)
        if before_commit:
            before_commit(db, key, stamp)
        if financial_digest(db) != before:
            raise ValueError("Financial records changed during a metadata repair; rolled back.")
        db.commit()
        return {"repair_key": key, "status": "applied", "financial_changes": 0}
    except Exception:
        db.rollback()
        raise


def reverse(db, key, actor, *, authorize=None, before_commit=None):
    actor = actor_text(actor)
    if db.in_transaction:
        raise ValueError("Start the reversal on an idle database connection.")
    try:
        db.execute("BEGIN IMMEDIATE")
        if authorize:
            authorize(db)
        row = db.execute("SELECT * FROM payment_detail_repairs WHERE repair_key=?", (key,)).fetchone() if exists(db, "payment_detail_repairs") else None
        if not row:
            raise ValueError("Repair was not found.")
        if not row["active_slot"]:
            db.rollback()
            return {"repair_key": key, "status": "already_reversed"}
        before = financial_digest(db)
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.execute("UPDATE payment_detail_repairs SET active_slot=NULL,reversed_at=?,reversed_by=? WHERE repair_key=?",
                   (stamp, actor, key))
        audit(db, key, "reverse", dict(row), {"reversed_at": stamp, "reversed_by": actor}, actor, stamp)
        if before_commit:
            before_commit(db, key, stamp)
        if financial_digest(db) != before:
            raise ValueError("Financial records changed during reversal; rolled back.")
        db.commit()
        return {"repair_key": key, "status": "reversed", "financial_changes": 0}
    except Exception:
        db.rollback()
        raise


def active(db, *, payment_id=None, report_key=None):
    if not exists(db, "payment_detail_repairs"):
        return None
    column, value = ("payment_id", payment_id) if payment_id is not None else ("report_source_key", report_key)
    row = db.execute(f"SELECT * FROM payment_detail_repairs WHERE {column}=? AND active_slot=1", (value,)).fetchone()
    if not row or anchor(db, row["payment_id"], row["report_source_key"]) != row["anchor_sha256"]:
        return None
    try:
        plan = json.loads(row["reviewed_plan"])
        event = plan["evidence"]["payments"][0]
        expected = (plan["payment_id"], plan["entity_id"], plan["report_source_key"], plan["anchor_sha256"],
                    event["paid_on"], event["method"], event.get("check_number"))
        stored = tuple(row[k] for k in ("payment_id", "entity_id", "report_source_key", "anchor_sha256",
                                       "business_date", "method", "check_number"))
        if row["repair_key"] != digest(plan) or expected != stored:
            return None
    except (ValueError, KeyError, TypeError, IndexError):
        return None
    return dict(row)


def decorate_payment(db, payment):
    result = dict(payment)
    repair = active(db, payment_id=result["id"])
    if repair:
        result.update(method=repair["method"], method_label=repair["method"], check_number=repair["check_number"],
                      business_date=repair["business_date"], detail_source="Verified source statement",
                      detail_repair_key=repair["repair_key"])
    return result


def decorate_event(db, event, source_key):
    repair = active(db, report_key=source_key)
    if repair:
        event.update(check_number=repair["check_number"], detail_source="Verified source statement")
    return event
