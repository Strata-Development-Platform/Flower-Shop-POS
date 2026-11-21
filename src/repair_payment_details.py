"""Review/apply/reverse one metadata repair; apply requires a new verified backup."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from app import payment_details


def backup(db, destination):
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(descriptor)
    with closing(sqlite3.connect(destination)) as copy:
        db.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or copy.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("The new database backup failed validation; no repair was applied.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preview = commands.add_parser("preview")
    preview.add_argument("database", type=Path)
    preview.add_argument("evidence", type=Path)
    preview.add_argument("review", type=Path)
    apply = commands.add_parser("apply")
    apply.add_argument("database", type=Path)
    apply.add_argument("plan", type=Path)
    apply.add_argument("--reviewed-sha256", required=True)
    apply.add_argument("--backup", type=Path, required=True)
    apply.add_argument("--actor", required=True)
    reverse = commands.add_parser("reverse")
    reverse.add_argument("database", type=Path)
    reverse.add_argument("repair_key")
    reverse.add_argument("--backup", type=Path, required=True)
    reverse.add_argument("--actor", required=True)
    args = parser.parse_args()
    mode = "ro" if args.command == "preview" else "rw"
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if args.command == "preview":
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            plan = payment_details.prepare(db, json.loads(args.evidence.read_text()), json.loads(args.review.read_text()))
            print(json.dumps({"reviewed_sha256": payment_details.digest(plan), "plan": plan}, indent=2))
        else:
            backup(db, args.backup)
            if args.command == "apply":
                plan = json.loads(args.plan.read_text())["plan"]
                result = payment_details.apply(db, plan, args.reviewed_sha256, args.actor)
            else:
                result = payment_details.reverse(db, args.repair_key, args.actor)
            print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
