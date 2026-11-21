"""Read-only comparison of captured Floranext receipts with existing payments.

This tool has no apply mode. It never imports payments, changes balances, or
rewrites a report snapshot. Evidence and output contain private financial data.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from app import financials


FORMAT = "floranext-payment-evidence-v1"
GENERIC_METHODS = {"", "online", "recorded", "unknown", "unclassified"}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             allow_nan=False).encode()).hexdigest()


def amount_cents(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount * 100 != (amount * 100).to_integral_value():
            raise ValueError
        return int(amount * 100)
    except (InvalidOperation, ValueError):
        raise ValueError("Receipt and allocation amounts must be positive with at most two decimal places.") from None


def validate(evidence):
    if (not isinstance(evidence, dict) or evidence.get("format") != FORMAT
            or evidence.get("coverage") != "selected-records" or not isinstance(evidence.get("payments"), list)):
        raise ValueError("Use a selected-records Floranext payment evidence file; this is not a complete-history import.")
    for event in evidence["payments"]:
        if not isinstance(event, dict):
            raise ValueError("Each receipt must be an object.")
        day = event.get("paid_on")
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("A receipt needs its actual paid-on date in YYYY-MM-DD format.")
        for field in ("account_source_id", "method", "evidence_reference"):
            if not isinstance(event.get(field), str) or not event[field].strip():
                raise ValueError(f"A receipt needs {field}.")
        if event.get("source_event_id") is not None and (
                not isinstance(event["source_event_id"], str) or not event["source_event_id"].strip()):
            raise ValueError("Use the native receipt ID or null; do not invent an ID.")
        if event.get("check_number") is not None and not isinstance(event["check_number"], str):
            raise ValueError("Check numbers must be text to preserve leading zeroes.")
        allocations = event.get("allocations")
        if not isinstance(allocations, list) or not allocations:
            raise ValueError("A receipt needs its invoice allocations.")
        for allocation in allocations:
            if not isinstance(allocation, dict) or not str(allocation.get("order_reference") or "").strip():
                raise ValueError("Each allocation needs its source invoice reference.")
        if sum(amount_cents(a.get("amount")) for a in allocations) != amount_cents(event.get("amount")):
            raise ValueError("Invoice allocations must equal the receipt total; partial captures need review.")
    return evidence


def table_exists(db, name):
    return bool(db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone())


def related_rows(db, table, eid):
    if not table_exists(db, table):
        return []
    return [dict(row) for row in db.execute(f'SELECT * FROM "{table}" WHERE entity_id=? ORDER BY rowid', (eid,))]


def compare(db, evidence):
    """Return proposed metadata only. Native IDs, account links and uniqueness
    are required for a confident candidate; amount alone is never sufficient.
    """
    validate(evidence)
    index = financials.OrderReferenceIndex.from_database(db)
    events = evidence["payments"]
    identities = Counter((e["account_source_id"], e.get("source_event_id") or digest(e)) for e in events)
    results = []
    for event in events:
        event_key = (event["account_source_id"], event.get("source_event_id") or digest(event))
        for allocation in event["allocations"]:
            result = {"source_event_id": event.get("source_event_id"),
                      "source_evidence_sha256": digest(event),
                      "order_reference": allocation["order_reference"],
                      "allocation_cents": amount_cents(allocation["amount"]),
                      "proposed_details": {k: event.get(k) for k in ("paid_on", "method", "check_number")},
                      "status": "needs_review", "reasons": []}
            results.append(result)
            reasons = result["reasons"]
            ref = index.export_reference({"Order #": allocation["order_reference"]})
            candidates = index.by_reference.get(ref, ())
            if len(candidates) != 1:
                reasons.append("Invoice reference is missing or ambiguous; do not match by customer name or amount.")
                continue
            eid = candidates[0]
            order = dict(db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone())
            payments = related_rows(db, "payments", eid)
            activity = related_rows(db, "imported_payment_activity", eid)
            collections = related_rows(db, "invoice_collections", eid)
            adjustments = related_rows(db, "invoice_adjustments", eid)
            result.update(entity_id=eid, matched_reference=order["increment_id"],
                          expected_state_sha256=digest([order, payments, activity, collections, adjustments]))
            if order["source"] != "archive":
                reasons.append("This is not an archived invoice; new POS records are protected.")
            if financials.is_cancelled(order.get("status"), order.get("detail_status")):
                reasons.append("Canceled invoices require reconciliation.")
            if (financials.cents(order.get("total_refunded")) or 0) != 0 or adjustments:
                reasons.append("Refunds or adjustments require reconciliation.")
            # A house-account profile ID is not necessarily a customer ID.
            # Never treat those two source identifier namespaces as equivalent.
            source_customer = event.get("customer_source_id")
            mapping = db.execute("SELECT customer_id FROM imported_customer_ids WHERE source_id=?",
                                 (source_customer,)).fetchone() if source_customer and table_exists(db, "imported_customer_ids") else None
            if not mapping or mapping[0] != order.get("customer_id"):
                reasons.append("Source account/customer link is not verified; account-profile IDs are not customer IDs.")
            if identities[event_key] != 1:
                reasons.append("Duplicate source receipt in capture.")
            if not event.get("source_event_id"):
                reasons.append("Native receipt ID was not captured; manual source verification is required.")
            if len(event["allocations"]) != 1:
                reasons.append("A receipt allocated to multiple invoices requires reconciliation.")
            # An archive may summarize several payments in one captured amount.
            # Do not split or combine those rows automatically.
            if collections or any(p["source"] != "archive" for p in payments):
                reasons.append("Invoice has POS collections or nonarchive payment rows; leave them unchanged.")
            matches = [p for p in payments if financials.cents(p.get("amount")) == result["allocation_cents"]]
            if not matches:
                result["status"] = "missing_payment"
                reasons.append("No existing payment matches; a new financial posting is outside this tool.")
                continue
            if len(payments) != 1 or len(matches) != 1:
                reasons.append("Multiple payment rows could represent split tenders or duplicate captures.")
                continue
            payment = matches[0]
            result.update(payment_id=payment["id"], existing_details={
                k: payment.get(k) for k in ("paid_at", "method", "check_number")})
            result["existing_report_activity"] = [{k: row.get(k) for k in
                ("source_key", "payment_date", "kind", "amount_cents", "method", "requires_review")} for row in activity]
            report_matches = [row for row in activity if row["kind"] == "House Account Payment"
                              and row["payment_date"] == event["paid_on"]
                              and row["amount_cents"] == result["allocation_cents"]
                              and row["method"].strip().casefold() == event["method"].strip().casefold()
                              and not row["requires_review"]]
            if activity:
                if len(activity) == 1 and len(report_matches) == 1:
                    result["existing_report_source_key"] = report_matches[0]["source_key"]
                else:
                    reasons.append("Existing imported report activity conflicts or has multiple rows; reconcile before linking.")
            existing = result["existing_details"]
            if existing["paid_at"] and str(existing["paid_at"]) != event["paid_on"]:
                reasons.append("Existing payment timestamp cannot be replaced by a date-only source record.")
            if existing["check_number"] and existing["check_number"] != event.get("check_number"):
                reasons.append("Existing check number conflicts with source evidence.")
            method = str(existing["method"] or "").strip().casefold()
            if method not in GENERIC_METHODS and method != event["method"].strip().casefold():
                reasons.append("Existing classified payment method needs explicit reconciliation.")
            if ("check" in event["method"].casefold() or "money order" in event["method"].casefold()) and not event.get("check_number"):
                reasons.append("Check or money-order reference was not captured.")
            if not reasons:
                result["status"] = "already_complete" if (
                    existing["paid_at"] == event["paid_on"] and existing["method"] == event["method"]
                    and existing["check_number"] == event.get("check_number")) else "confident_candidate"
    # A single target must not be enriched from two different source events.
    target_counts = Counter(r["payment_id"] for r in results if "payment_id" in r)
    for result in results:
        if target_counts.get(result.get("payment_id"), 0) > 1:
            result["status"] = "needs_review"
            result["reasons"].append("Several captured allocations target the same payment row.")
    return {"format": "payment-detail-preview-v1", "mode": "read-only", "coverage": "selected-records",
            "source_sha256": digest(evidence), "counts": dict(Counter(r["status"] for r in results)),
            "database_changes": 0, "results": results}


def run(database, evidence):
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        return compare(db, evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.database, json.loads(args.evidence.read_text())), indent=2))
