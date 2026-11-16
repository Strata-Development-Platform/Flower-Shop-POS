#!/usr/bin/env python3
"""Repair archived house-account balances from the per-invoice Remaining column."""

import argparse
from contextlib import closing
import csv
from datetime import date, datetime, timezone
from pathlib import Path
import re
import sqlite3
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import financials, receivables


def prepare_import(db, source, as_of, *, ledger=None):
    reader = csv.DictReader(source, strict=True)
    headers = [header.strip().casefold() for header in (reader.fieldnames or [])]
    if len(headers) != len(set(headers)) or not {"order number", "remaining"} <= set(headers):
        raise ValueError("Use a CSV with Order Number and Remaining columns.")
    reader.fieldnames = headers
    ledger = ledger or financials.OrderLedger(db)
    report = receivables.Receivables(db, ledger)
    planned = {}
    errors = []
    for row in reader:
        reference = str(row["order number"] or "").strip()
        ref = ledger.export_reference({"Order #": reference})
        invoices = [invoice for eid in ledger.by_reference.get(ref, ())
                    if (invoice := report.invoice(eid)) is not None]
        try:
            if len(invoices) != 1:
                raise ValueError("Expected exactly one matching house-account invoice.")
            invoice = invoices[0]
            if not invoice["account_key"]:
                raise ValueError("Link the POS invoice to a verified buyer first.")
            if invoice["business_date"] and invoice["business_date"] > as_of:
                raise ValueError("The invoice date is after the source balance date.")
            amount = (row["remaining"] or "").strip().removeprefix("$").strip()
            if not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?", amount):
                raise ValueError("Enter Remaining as a nonnegative amount in dollars and cents.")
            balance = receivables.verified_amount(amount.replace(",", ""), invoice["invoice_total"])
            eid = invoice["entity_id"]
            previous = report.reviews.get(eid)
            previous_day = financials.date_text(previous["verified_at"]) if previous else None
            if previous_day and previous_day > as_of and (
                    balance != previous["balance_cents"] or invoice["evidence"] != previous["evidence"]):
                raise ValueError("A newer verification exists. Check the current statement.")
            if eid in planned and planned[eid][0] != balance:
                raise ValueError("This invoice has two different Remaining amounts in the file.")
            unchanged = previous and balance == previous["balance_cents"] and invoice["evidence"] == previous["evidence"]
            planned[eid] = (balance, invoice["evidence"], unchanged)
        except ValueError as exc:
            errors.append(f"CSV line {reader.line_num} ({reference or 'blank reference'}): {exc}")
    if not planned and not errors:
        errors.append("No invoice rows were found.")
    return planned, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Path to the POS SQLite database")
    parser.add_argument("csv_file", type=Path, help="CSV from verified Imported invoice balances")
    parser.add_argument("--as-of", required=True, type=date.fromisoformat, help="Date the balances were checked")
    parser.add_argument("--apply", action="store_true", help="Save the verified balances. The default previews the import.")
    args = parser.parse_args()
    as_of = args.as_of.isoformat()
    if args.as_of > datetime.now(financials.SHOP_TIME).date():
        parser.error("The source balance date cannot be in the future.")
    mode = "rw" if args.apply else "ro"
    try:
        with closing(sqlite3.connect(f"{args.database.resolve().as_uri()}?mode={mode}", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if args.apply else "BEGIN")
            with args.csv_file.open(encoding="utf-8-sig", newline="") as source:
                planned, errors = prepare_import(db, source, as_of)
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            changes = {eid: (balance, evidence) for eid, (balance, evidence, unchanged) in planned.items() if not unchanged}
            if args.apply:
                at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                note = f"Imported house-account payment records, verified {as_of}"
                for eid, (balance, evidence) in changes.items():
                    receivables.save_review(db, eid, balance, evidence, note, at, actor="migration")
    except (OSError, ValueError, sqlite3.Error, csv.Error) as exc:
        print(f"Import stopped: {exc}", file=sys.stderr)
        return 1
    print(f"{'Applied' if args.apply else 'Preview'}: {len(planned)} invoices matched, "
          f"{len(changes)} balances {'saved' if args.apply else 'to save'}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
