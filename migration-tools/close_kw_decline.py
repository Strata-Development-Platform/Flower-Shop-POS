"""King William only. Run with the POS stopped and an up-to-date backup.
python3 close_kw_decline.py /absolute/path/to/pos.sqlite --apply
Without --apply, only inspect. Never contacts CardPointe or deletes history.
"""
import argparse
import getpass
import hashlib
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

# Pin the original attempt, merchant and checkout without publishing their identifiers.
TARGET = "67a3f90bc882d63c6f6248723d628b5183fc746efb45782d8ed38858e16f979a"

def matches(row):
    return all(isinstance(v, str) for v in row) and hashlib.sha256("|".join(row).encode()).hexdigest() == TARGET


def run(path, apply):
    mode = "rw" if apply else "ro"
    db = sqlite3.connect(path.resolve(strict=True).as_uri()+"?mode="+mode,uri=True)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            candidates = db.execute("""SELECT id,merchant,checkout_key,status
                FROM gateway_payment_attempts WHERE provider='cardpointe' AND environment='uat'
                AND amount_cents=527 AND ledger_key IS NULL""")
            found = [row for row in candidates if matches(row[:3])]
            if len(found) != 1:
                raise SystemExit("Stopped. Missing or mismatched sandbox attempt.")
            attempt, _, key, status = found[0]
            if status=="declined":
                print("Already declined. No changes.")
                return
            if status!="review" or db.execute("SELECT mode FROM cardpointe_environment WHERE id=1").fetchone()!=("uat",):
                raise SystemExit("Stopped. Status or environment changed.")
            for table,column,value in [
                ("checkout_requests","request_key",key),
                ("account_collection_requests","request_key",key),
                ("gateway_reversals","attempt_id",attempt),
                ("inventory_reservations","request_key","card:"+key)]:
                if db.execute(f"SELECT 1 FROM {table} WHERE {column}=?",(value,)).fetchone():
                    raise SystemExit("Stopped. Related record requires review in "+table)
            if not apply:
                print("Matched King William $5.27 UAT attempt in review. No changes.")
                return
            now=datetime.now(timezone.utc).isoformat()
            changed=db.execute("UPDATE gateway_payment_attempts SET status='declined',updated_at=? WHERE id=? AND status='review'",(now,attempt))
            if changed.rowcount!=1:
                raise RuntimeError("Unexpected row count")
            db.execute("""INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new)
                VALUES(?,?,'gateway_payment_attempts',?,'status','review','declined')""",
                (now,"maintenance/"+getpass.getuser()+" (operator reported CardPointe sandbox decline)",attempt))
            if db.execute("SELECT status FROM gateway_payment_attempts WHERE id=?",(attempt,)).fetchone()!=("declined",):
                raise RuntimeError("Verification failed")
        print("Recorded decline for "+attempt+". History retained. No refund or new charge.")
    finally:
        db.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database",type=Path)
    parser.add_argument("--apply",action="store_true")
    args=parser.parse_args()
    run(args.database,args.apply)
