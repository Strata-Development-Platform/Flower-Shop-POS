#!/usr/bin/env python3
"""Backfill historical order locations from the Floranext store crosswalk.

map CSV columns: entity_id, increment_id, order_base, location_id
Sets selling_location_id and fulfillment_location_id for every order; opening
house-account invoices (9000001-9000035) default to KWF Central.
"""
import csv, sqlite3, sys

DB = sys.argv[1]
MAP = sys.argv[2]

db = sqlite3.connect(DB)
db.execute("PRAGMA foreign_keys=ON")
rows = list(csv.DictReader(open(MAP, newline="", encoding="utf-8-sig")))
db.execute("BEGIN IMMEDIATE")
n = 0
for r in rows:
    try:
        eid = int(r["entity_id"]); loc = int(r["location_id"])
    except (KeyError, ValueError):
        continue
    db.execute("UPDATE orders SET selling_location_id=?, fulfillment_location_id=? WHERE entity_id=?",
               (loc, loc, eid))
    n += 1
db.execute("UPDATE orders SET selling_location_id=1, fulfillment_location_id=1 WHERE entity_id BETWEEN 9000001 AND 9000035")
db.commit()
counts = {loc: cnt for loc, cnt in db.execute(
    "SELECT selling_location_id, count(*) FROM orders GROUP BY selling_location_id ORDER BY selling_location_id")}
nulls = db.execute("SELECT count(*) FROM orders WHERE selling_location_id IS NULL").fetchone()[0]
print({"updated": n, "by_location": counts, "null_location": nulls})
print("integrity", db.execute("PRAGMA integrity_check").fetchone()[0])
db.close()
