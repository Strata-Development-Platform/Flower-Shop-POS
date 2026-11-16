#!/usr/bin/env python3
"""Import missing invoice tax from an imported charge-basis sales tax CSV."""

import argparse
from collections import defaultdict
from contextlib import closing
import csv
from datetime import datetime, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import financials


def adjusted_sale_total(entry, sale_day, sale_total, adjustments):
    if (not sale_day or sale_day != entry["business_date"] or sale_total is None or not adjustments
            or entry["grid_total"] != entry["invoice_total"] or entry["captured_total"] != entry["invoice_total"]):
        return None
    if len({tuple(sorted(row.items())) for row in adjustments}) != len(adjustments):
        return None
    amounts = []
    for row in adjustments:
        day = financials.date_text(row["Order Date"])
        amount = financials.cents(row["Grand Total"])
        if not day or day < sale_day or amount is None:
            return None
        amounts.append(amount)
    return sale_total + sum(amounts)


def reconciled_by_adjustments(entry, sale_day, sale_total, adjustments):
    total = adjusted_sale_total(entry, sale_day, sale_total, adjustments)
    return total is not None and total == entry["invoice_total"]


def reconciled_by_split_tender(entry, sales):
    gross = entry["invoice_total"]
    if (len(sales) < 2 or entry["kind"] != "Invoice" or gross is None
            or entry["grid_total"] != gross or entry["captured_total"] != gross or entry["paid"] != gross):
        return False
    methods = {str(row.get("Payment Method") or "").strip().casefold() for row in sales}
    if "" in methods or len(methods) != len(sales):
        return False
    amounts = []
    for row in sales:
        day = financials.date_text(row["Order Date"])
        amount = financials.cents(row["Grand Total"])
        if not day or day != entry["business_date"] or amount is None or not 0 < amount < gross:
            return False
        amounts.append(amount)
    return sum(amounts) == gross


def plan_reviews(ledger, source):
    reader = csv.DictReader(source, strict=True)
    required = {"Order #", "Order Date", "Transaction Type", "Grand Total", "Tax"}
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("Expected a charge-basis sales tax CSV.")
    return plan_review_rows(ledger, reader)


def plan_review_rows(ledger, rows):
    candidates = defaultdict(set)
    sales = defaultdict(list)
    adjustments = defaultdict(list)
    for row in rows:
        if row["Transaction Type"] == "House Account Payment":
            raise ValueError("Re-export the report using House Account Charges.")
        kind = row["Transaction Type"]
        if kind not in {"Sale", "House Account Charge", "Adjustment"}:
            continue
        ref = ledger.export_reference(row)
        if len(ledger.by_reference.get(ref, ())) != 1:
            continue
        if kind == "Adjustment":
            adjustments[ref].append(row)
            continue
        if kind == "Sale":
            sales[ref].append(row)
        key = (ref, financials.date_text(row["Order Date"]), financials.cents(row["Grand Total"]))
        candidates[key].add(financials.cents(row["Tax"]))
    if not candidates:
        raise ValueError("No uniquely matched sale or charge references in the source.")
    planned = {}
    unresolved = 0
    for entry in ledger.entries.values():
        if (entry["source"] == "clone" or not entry["included"]
                or entry["kind"] != "Invoice" or entry["tax"] is not None
                or (entry["grid_total"] is None and entry["captured_total"] is None)):
            continue
        ref = financials.order_reference(entry["increment_id"])
        day, gross = entry["business_date"], entry["invoice_total"]
        matches = candidates[ref, day, gross]
        order_sales, order_adjustments = sales[ref], adjustments[ref]
        if not matches:
            if len(order_sales) == 1 and reconciled_by_adjustments(
                    entry, financials.date_text(order_sales[0]["Order Date"]),
                    financials.cents(order_sales[0]["Grand Total"]), order_adjustments):
                amounts = [financials.cents(row["Tax"]) for row in order_sales + order_adjustments]
                if None not in amounts:
                    matches = {sum(amounts)}
            elif not order_adjustments and reconciled_by_split_tender(entry, order_sales):
                amounts = [financials.cents(row["Tax"]) for row in order_sales]
                if None not in amounts:
                    matches = {sum(amounts)}
        if day and len(matches) == 1:
            tax = next(iter(matches))
            if tax is not None and 0 <= tax <= gross:
                planned[entry["entity_id"]] = (ref, day, gross, tax)
                continue
        unresolved += 1
    return planned, unresolved


def save_reviews(db, reviews, source_hash):
    db.execute("""CREATE TABLE IF NOT EXISTS invoice_tax_reviews (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        order_reference TEXT NOT NULL,
        business_date TEXT NOT NULL,
        invoice_total_cents INTEGER NOT NULL CHECK (invoice_total_cents >= 0),
        tax_cents INTEGER NOT NULL CHECK (tax_cents BETWEEN 0 AND invoice_total_cents),
        source_sha256 TEXT NOT NULL,
        verified_at TEXT NOT NULL
    )""")
    at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for entity_id, (ref, day, gross, tax) in reviews.items():
        previous = db.execute("SELECT * FROM invoice_tax_reviews WHERE entity_id=?", (entity_id,)).fetchone()
        if previous is not None:
            raise ValueError("An existing tax review needs manual verification before replacement.")
        db.execute("INSERT INTO invoice_tax_reviews VALUES (?,?,?,?,?,?,?)",
                   (entity_id, ref, day, gross, tax, source_hash, at))
        detail = json.dumps({"business_date": day, "invoice_total_cents": gross, "tax_cents": tax,
                             "source_sha256": source_hash})
        db.execute("""INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new)
                      VALUES (?,'migration','invoice_tax_reviews',?,'verified_tax',NULL,?)""",
                   (at, str(entity_id), detail))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("charge_csv", type=Path, help="Export using Order Date and House Account Charges.")
    parser.add_argument("--apply", action="store_true", help="Save reviews. The default previews the import.")
    args = parser.parse_args()
    mode = "rw" if args.apply else "ro"
    try:
        content = args.charge_csv.read_bytes()
        with closing(sqlite3.connect(f"{args.database.resolve().as_uri()}?mode={mode}", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
            source = io.StringIO(content.decode("utf-8-sig"), newline="")
            planned, unresolved = plan_reviews(financials.OrderLedger(db), source)
            if args.apply and planned:
                save_reviews(db, planned, sha256(content).hexdigest())
    except (OSError, ValueError, sqlite3.Error, csv.Error) as exc:
        print(f"Import stopped: {exc}", file=sys.stderr)
        return 1
    print(f"{'Applied' if args.apply else 'Preview'}: {len(planned)} invoice tax amounts, "
          f"{unresolved} unresolved; verified tax totals {sum(row[3] for row in planned.values()) / 100:,.2f}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
