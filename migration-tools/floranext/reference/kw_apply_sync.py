#!/usr/bin/env python3
"""Apply a King William delta bundle to the live POS database (host side).

Reuses the proven archive importer (customers, orders, items, payments) from
/srv/flower-pos/customer-01/migration, then assigns store locations, appends
report rows, de-duplicates payments, and reports counts.
"""
import argparse, json, os, re, sqlite3, sys

MIG = "/srv/flower-pos/customer-01/migration"
sys.path.insert(0, MIG)
import kw_import_archive as kwi


def load_store_map(folder):
    """Sale rows in each store export map an order base to its POS location."""
    mapping = {}
    for name, loc in (("sales-wp.csv", 2), ("sales-kwf.csv", 1), ("sales-unassigned.csv", 1)):
        path = os.path.join(folder, name)
        if not os.path.exists(path):
            continue
        for row in kwi.rows_csv(path):
            if (row.get("Transaction Type") or "").strip() != "Sale":
                continue
            m = re.match(r"^(\d+)", str(row.get("Order #") or "").strip().replace("\ufeff", ""))
            if m:
                mapping.setdefault(m.group(1), loc)
    return mapping


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--db", required=True)
    args = ap.parse_args()
    folder, db_path = args.dir, args.db
    details = os.path.join(folder, "order-details.jsonl")
    if not os.path.exists(details):
        details = None
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    imp = kwi.Importer(db_path, folder, details)
    customers = imp.import_customers()
    catalog = imp.import_catalog()
    orders, items, pays = imp.import_orders()
    smap = load_store_map(folder)
    db.execute("BEGIN IMMEDIATE")
    placed = {}
    for g in kwi.rows_jsonl(os.path.join(folder, "orders-grid-rows.jsonl")):
        eid = kwi.as_int(g.get("entity_id"))
        if eid is None:
            continue
        base, _ = kwi.split_suffix(g.get("increment_id"))
        loc = smap.get(str(base), 1)
        db.execute("UPDATE orders SET selling_location_id=?, fulfillment_location_id=? WHERE entity_id=?",
                   (loc, loc, eid))
        placed[loc] = placed.get(loc, 0) + 1
    reports = 0
    sales_path = os.path.join(folder, "report-sales-full-history.csv")
    if os.path.exists(sales_path):
        for row in kwi.rows_csv(sales_path):
            data = json.dumps(row, ensure_ascii=False)
            db.execute("INSERT INTO report_sales(data) VALUES(?)", (data,))
            db.execute("INSERT INTO report_sales_tax(data) VALUES(?)", (data,))
            reports += 1
    db.execute("DELETE FROM payments WHERE rowid NOT IN ("
               "SELECT min(rowid) FROM payments GROUP BY entity_id, method, amount, coalesce(raw,''))")
    db.execute("DELETE FROM report_sales WHERE rowid NOT IN (SELECT min(rowid) FROM report_sales GROUP BY data)")
    db.execute("DELETE FROM report_sales_tax WHERE rowid NOT IN (SELECT min(rowid) FROM report_sales_tax GROUP BY data)")
    db.commit()
    summary = {"customers": customers, "catalog": catalog, "orders": orders, "items": items,
               "payments": pays, "placed": placed, "report_rows": reports,
               "integrity": db.execute("PRAGMA integrity_check").fetchone()[0],
               "db_orders": db.execute("SELECT count(*) FROM orders").fetchone()[0],
               "db_items": db.execute("SELECT count(*) FROM order_items").fetchone()[0],
               "db_payments": db.execute("SELECT count(*) FROM payments").fetchone()[0]}
    print(json.dumps(summary, indent=1))
    db.close()


if __name__ == "__main__":
    main()
