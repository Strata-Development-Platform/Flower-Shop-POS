"""Preview or import a dated CSV of historical payments for existing order references."""
import argparse
from contextlib import closing
import csv
from datetime import date
import hashlib
from io import TextIOWrapper, BytesIO
import json
from pathlib import Path
import sqlite3

from app import financials, imported_payments

COLUMNS = {"Order #", "Order Date", "Transaction Type", "Grand Total", "Payment Method"}


def run(database, source, start, through, apply=False):
    if start > through:
        raise ValueError("The start date must not follow the end date.")
    contents = source.read_bytes()
    with TextIOWrapper(BytesIO(contents), encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not COLUMNS.issubset(reader.fieldnames or []):
            raise ValueError("CSV needs these headings: " + ", ".join(sorted(COLUMNS)))
        rows = [{column: row[column] for column in COLUMNS} for row in reader]
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=rw", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        ledger = financials.OrderLedger(db)
        result = imported_payments.save_snapshot(db, ledger, rows, start.isoformat(), through.isoformat(),
                                                  hashlib.sha256(contents).hexdigest())
        if apply:
            db.commit()
        else:
            db.rollback()
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("csv_file", type=Path)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", action="store_true", help="Record the import. The default rolls back after preview.")
    args = parser.parse_args()
    print(json.dumps(run(args.database, args.csv_file, args.start, args.through, args.apply), indent=2))
