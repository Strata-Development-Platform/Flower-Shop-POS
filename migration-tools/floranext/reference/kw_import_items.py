#!/usr/bin/env python3
"""Import order line items from the growing order-detail crawl into the live POS.

Idempotent per order: existing items are replaced. Safe to rerun as the crawl
advances. Does not touch orders/payments other than promoting the order source.
"""
import json, re, sqlite3, sys

DB = sys.argv[1]
DETAILS = sys.argv[2]

def money(v):
    m = re.search(r"[-+]?\s*\$?\s*[\d,]+(?:\.\d+)?", str(v or ""))
    if not m:
        return None
    try:
        return round(float(re.sub(r"[$,\s]", "", m.group(0))), 2)
    except ValueError:
        return None

db = sqlite3.connect(DB)
db.row_factory = sqlite3.Row
n_items = n_orders = 0
db.execute("BEGIN IMMEDIATE")
for line in open(DETAILS):
    line = line.strip()
    if not line:
        continue
    rec = json.loads(line)
    try:
        eid = int(rec["entity_id"])
    except (KeyError, ValueError):
        continue
    item_tbl = None
    for t in rec.get("tables") or []:
        hs = [str(h).lower() for h in (t.get("headers") or [])]
        if "product" in hs and "row total" in hs:
            item_tbl = t
            break
    if not item_tbl:
        continue
    db.execute("DELETE FROM order_items WHERE entity_id=?", (eid,))
    for i, row in enumerate(item_tbl.get("rows") or [], 1):
        row = list(row) + [""] * (9 - len(row))
        product = str(row[1])
        name = product.split("\n")[0].strip()
        m = re.search(r"ID:\s*([A-Za-z0-9_-]+)", product)
        sku = m.group(1) if m else None
        variant = "Standard" if "Standard" in product else None
        db.execute("INSERT INTO order_items(entity_id,line_no,name,variant,category,sku,product_id,qty,price,subtotal,tax,discount,row_total,catalog_price,source) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (eid, i, name or None, variant, row[2].strip() or None, sku, None,
                    money(row[4]), money(row[3]), money(row[5]), money(row[6]), money(row[7]), money(row[8]), None, "archive"))
        n_items += 1
    db.execute("UPDATE orders SET source='archive' WHERE entity_id=?", (eid,))
    n_orders += 1
db.commit()
db.close()
print("orders updated", n_orders, "items", n_items)
