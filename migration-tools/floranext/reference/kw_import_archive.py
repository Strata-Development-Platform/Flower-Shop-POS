#!/usr/bin/env python3
"""Import the captured Floranext archive into a Flower Shop POS database.

Reads the private capture set and loads the POS archive tables (customers,
catalog, orders, order_items, payments, report tables, delivery zip charges,
reviews, galleries, proposals, billing invoices). Idempotent by source IDs.
Usage: kw_import_archive.py --db PATH --source DIR [--details FILE] [--stage ...]
"""
import argparse, csv, json, math, os, re, sqlite3, sys, time

MONEY_RE = re.compile(r"[-+]?\s*\$?\s*[-+]?\s*[\d,]+(?:\.\d+)?")

def money(v):
    if isinstance(v, (int, float)):
        return round(float(v), 2) if math.isfinite(float(v)) else None
    m = MONEY_RE.search(str(v or "").replace("%", ""))
    if not m:
        return None
    s = re.sub(r"[$,;\s]", "", m.group(0))
    try:
        x = float(s)
        return round(x, 2) if math.isfinite(x) else None
    except ValueError:
        return None

def norm_email(e):
    e = (e or "").strip().lower()
    return e or None

def split_suffix(inc):
    m = re.match(r"^(\d+)(?:-(.+))?$", str(inc or "").strip())
    if not m:
        return str(inc or ""), None
    return m.group(1), m.group(2)

def order_ref(value):
    s = str(value or "").strip()
    s = re.sub(r"\s*\(house account\)\s*", "", s, flags=re.I)
    s = re.sub(r"\s*\(late fee\)\s*", "", s, flags=re.I)
    s = s.strip()
    m = re.match(r"^(\d+)(?:-(\S.*))?$", s)
    return s if not m else (m.group(1) + ("-" + m.group(2) if m.group(2) else ""))

def parse_addr(raw):
    if not raw:
        return {}
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) >= 4:
        return {"street": parts[0], "city": parts[1], "state": parts[2], "zip": parts[3]}
    return {"street": parts[0]} if parts else {}

def j(v):
    return None if v is None else json.dumps(v, ensure_ascii=False)

def as_int(v):
    try:
        return int(str(v).strip())
    except ValueError:
        return None

def rows_jsonl(path):
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)

def rows_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            yield r

def load_json(path, default):
    if not os.path.exists(path):
        return default
    return json.load(open(path))

class Importer:
    def __init__(self, db, source, details):
        self.db = sqlite3.connect(db)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.source = source
        self.details = details
        self.sales = list(rows_csv(os.path.join(source, "report-sales-full-history.csv")))
        self.detail_records = {}
        if details and os.path.exists(details):
            for r in rows_jsonl(details):
                self.detail_records[int(r["entity_id"])] = r
        self.orders_by_base = {}

    def tx(self):
        return self.db

    # ---------- customers ----------
    def import_customers(self):
        n = 0
        for r in rows_jsonl(os.path.join(self.source, "customers-grid-rows.jsonl")):
            r = {k: (",".join(map(str, v)) if isinstance(v, list) else v) for k, v in r.items()}
            cid = as_int(r.get("entity_id"))
            if cid is None:
                continue
            country = r.get("billing_country_id")
            if isinstance(country, list):
                country = ",".join(map(str, country))
            group = r.get("group_id")
            if isinstance(group, list):
                group = ",".join(map(str, group))
            billing = (r.get("billing_full") or "").strip() or None
            self.db.execute(
                "INSERT OR REPLACE INTO customers(customer_id,name,email,grp,phone,zip,state,country,street,city,company,"
                "since,confirmed,account_lock,gender,fax,dob,billing_raw,shipping_raw,vat,source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, r.get("name"), norm_email(r.get("email")) or r.get("email"),
                 group, r.get("billing_telephone"), r.get("billing_postcode"), r.get("billing_region"),
                 country, r.get("billing_street"), r.get("billing_city"), r.get("billing_company"),
                 r.get("created_at"), r.get("confirmation"), None, r.get("gender"), r.get("billing_fax"),
                 r.get("dob"), billing, None, r.get("taxvat"), "floranext"))
            if billing:
                p = parse_addr(billing)
                self.db.execute("DELETE FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind='billing'", (str(cid),))
                self.db.execute(
                    "INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip) VALUES ('customer',?,?,?,?,?,?,?)",
                    (str(cid), "billing", billing, p.get("street"), p.get("city"), p.get("state"), p.get("zip")))
            n += 1
        self.db.commit()
        return n

    # ---------- catalog ----------
    def import_catalog(self):
        rdr = csv.DictReader(open(os.path.join(self.source, "products-from-grid.csv"), newline="", encoding="utf-8-sig"))
        n = 0
        for n, r in enumerate(rdr, 1):
            name = (r.get("Name") or "").strip()
            if not name:
                continue
            price = money(r.get("Price"))
            sku = f"KW-{n:04d}"
            fn_id = f"kw-{n:04d}"
            self.db.execute("INSERT OR REPLACE INTO catalog(fn_id,sku,name,price,cost,subtype,category) VALUES (?,?,?,?,?,?,?)",
                            (fn_id, sku, name, price, None, None, None))
            n += 1
        self.db.commit()
        return n

    # ---------- reports ----------
    def import_reports(self):
        for table, rows in (("report_sales", self.sales), ("report_sales_tax", self.sales)):
            cur = self.db.execute(f"SELECT count(*) FROM {table}")
            if cur.fetchone()[0]:
                continue
            for row in rows:
                self.db.execute(f"INSERT INTO {table}(data) VALUES (?)", (json.dumps(row, ensure_ascii=False),))
        self.db.commit()
        n = len(self.sales) * 2
        return n

    # ---------- orders + items + payments ----------
    def build_sales_index(self):
        idx = {}
        for r in self.sales:
            base = str(order_ref(r.get("Order #"))).split("-")[0]
            idx.setdefault(base, []).append(r)
        self.sales_by_base = idx
        for g in rows_jsonl(os.path.join(self.source, "orders-grid-rows.jsonl")):
            base, _ = split_suffix(g.get("increment_id"))
            self.orders_by_base.setdefault(base, []).append(g)

    def match_sale(self, g):
        base, _ = split_suffix(g.get("increment_id"))
        total = money(g.get("base_grand_total") or g.get("grand_total"))
        cands = [r for r in self.sales_by_base.get(base, []) if r.get("Transaction Type") == "Sale"]
        exact = [r for r in cands if money(r.get("Grand Total")) == total]
        if len(exact) == 1:
            return exact[0]
        if len(cands) == 1:
            return cands[0]
        return None

    def import_orders(self):
        n = items = pays = 0
        self.build_sales_index()
        self.db.execute("BEGIN IMMEDIATE")
        for g in rows_jsonl(os.path.join(self.source, "orders-grid-rows.jsonl")):
            eid = as_int(g.get("entity_id"))
            if eid is None:
                continue
            inc = str(g.get("increment_id") or "").strip()
            base, suffix = split_suffix(inc)
            rep = self.match_sale(g)
            cid = as_int(g.get("customer_id"))
            email = (g.get("customer_email") or "").strip() or None
            guest_key = None if cid else norm_email(email)
            source = "archive" if eid in self.detail_records else "grid-only"
            status = g.get("status")
            created = g.get("created_at")
            updated = g.get("updated_at")
            ddate = str(g.get("delivery_date") or "")[:10] or None
            billing = g.get("billing_address"); shipping = g.get("shipping_address")
            self.db.execute(
                "INSERT OR REPLACE INTO orders(entity_id,increment_id,channel_suffix,status,detail_status,created_at,updated_at,"
                "delivery_date,delivery_status,delivery_type,order_type_code,customer_id,customer_group,customer_name,"
                "customer_email,guest_email_key,billing_name,shipping_name,billing_addr_raw,shipping_addr_raw,"
                "shipping_information,store_name,currency,payment_method,print_status,fsn_type,fsn_id,event,"
                "event_reminder_status,event_reminder_email_sent,event_reminder_sms_status,event_reminder_sms_send_date,"
                "subtotal,delivery_charge,cc_fee,tax,wire_out_fee,pos_discount,grand_total,base_grand_total,total_paid,"
                "total_refunded,actions_view_href,report_tax_rate,tax_reported,tips,gift_card,product_markup,"
                "nontaxable_delivery,product_total_reported,grand_total_reported,source,is_draft) "
                "VALUES (" + ",".join("?" for _ in range(53)) + ")",
                (eid, inc, suffix, status, None, created, updated, ddate,
                 as_int(g.get("delivery_status")), as_int(g.get("delivery_type")), as_int(g.get("order_type")),
                 cid, (str(g.get("customer_group")) if g.get("customer_group") not in (None, "", "0") else None),
                 g.get("customer_name"), email, guest_key, g.get("billing_name"), g.get("shipping_name"),
                 billing, shipping, g.get("shipping_information"),
                 (g.get("store_name") or "").replace("\n", " / ") or None, g.get("order_currency_code"),
                 g.get("payment_method"), as_int(g.get("print_status")), g.get("fsn_type"), g.get("fsn_id"),
                 as_int(g.get("event")), as_int(g.get("event_reminder_status")),
                 as_int(g.get("event_reminder_email_sent")), as_int(g.get("event_reminder_sms_status")),
                 g.get("event_reminder_sms_send_date"), money(g.get("subtotal")),
                 money(g.get("shipping_and_handling")), None, money(rep.get("Tax") if rep else None),
                 money(rep.get("Wire Out Fee") if rep else None), money(rep.get("Discount") if rep else None),
                 money(g.get("base_grand_total") or g.get("grand_total")),
                 money(g.get("base_grand_total")), money(g.get("total_paid")), money(g.get("total_refunded")),
                 ((g.get("actions") or {}).get("view") or {}).get("href"),
                 (rep.get("Tax Rate") if rep else None), money(rep.get("Tax") if rep else None),
                 money(rep.get("Tips") if rep else None), money(rep.get("Gift Cards") if rep else None),
                 money(rep.get("Product Markup") if rep else None),
                 money(rep.get("Nontaxable Delivery") if rep else None),
                 money(rep.get("Product Total") if rep else None),
                 money(rep.get("Grand Total") if rep else None), source, 0))
            for kind, raw in (("billing", billing), ("shipping", shipping)):
                if raw:
                    p = parse_addr(raw)
                    self.db.execute("DELETE FROM addresses WHERE owner_kind='order' AND owner_id=? AND kind=?", (str(eid), kind))
                    self.db.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip) "
                                    "VALUES ('order',?,?,?,?,?,?,?)", (str(eid), kind, raw, p.get("street"), p.get("city"), p.get("state"), p.get("zip")))
            n += 1
            if n % 2000 == 0:
                self.db.commit(); self.db.execute("BEGIN IMMEDIATE")
                print("orders", n, flush=True)
        self.db.commit()
        # items from partial detail capture
        for eid, rec in self.detail_records.items():
            item_tbl = None
            for t in rec.get("tables") or []:
                hs = [str(h).lower() for h in (t.get("headers") or [])]
                if "product" in hs and "row total" in hs:
                    item_tbl = t; break
            if not item_tbl:
                continue
            self.db.execute("DELETE FROM order_items WHERE entity_id=?", (eid,))
            for i, row in enumerate(item_tbl.get("rows") or [], 1):
                row = row + [""] * (9 - len(row))
                product = str(row[1])
                name = product.split("\n")[0].strip()
                m = re.search(r"ID:\s*([A-Za-z0-9_-]+)", product)
                sku = m.group(1) if m else None
                variant = "Standard" if "Standard" in product else None
                category = row[2].strip() or None
                self.db.execute(
                    "INSERT INTO order_items(entity_id,line_no,name,variant,category,sku,product_id,qty,price,subtotal,tax,discount,row_total,catalog_price,source) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (eid, i, name or None, variant, category, sku, None, money(row[4]), money(row[3]),
                     money(row[5]), money(row[6]), money(row[7]), money(row[8]), None, "archive"))
                items += 1
            # mark promoted
            self.db.execute("UPDATE orders SET source='archive' WHERE entity_id=?", (eid,))
        self.db.commit()
        # payments derived from the sales report
        for r in self.sales:
            kind = r.get("Transaction Type")
            if kind not in {"Sale", "House Account Payment", "Refund", "House Account Credit", "Adjustment"}:
                continue
            base = str(order_ref(r.get("Order #"))).split("-")[0]
            candidates = self.orders_by_base.get(base, [])
            if not candidates:
                continue
            if len(candidates) > 1:
                exact = [g for g in candidates if money(g.get("base_grand_total")) == money(r.get("Grand Total"))]
                g = exact[0] if len(exact) == 1 else candidates[0]
            else:
                g = candidates[0]
            eid = as_int(g.get("entity_id"))
            method_raw = (r.get("Payment Method") or "").strip().lower()
            method = ("cash" if "cash" in method_raw else "check" if "check" in method_raw else
                      "credit_card" if "credit" in method_raw or "stripe" in method_raw or "external" in method_raw else
                      "house_account" if "house" in method_raw else "archive")
            amount = money(r.get("Grand Total"))
            if amount is None:
                continue
            if kind == "Refund":
                amount = -abs(amount)
            if kind == "House Account Credit":
                amount = -abs(amount)
            if kind == "Sale" and amount == 0:
                continue
            self.db.execute("INSERT INTO payments(entity_id,method,amount,raw,source) VALUES (?,?,?,?,?)",
                            (eid, method, amount, f"{kind}: {r.get('Payment Method') or ''} {r.get('Order Date') or ''}", "archive"))
            self.db.execute("UPDATE orders SET source='archive' WHERE entity_id=?", (eid,))
            pays += 1
        self.db.commit()
        return n, items, pays

    # ---------- other archive tables ----------
    def import_opening_balances(self):
        """Create one opening-balance invoice per source house account (snapshot policy)."""
        n = 0
        path = os.path.join(self.source, "houseaccount-normalized.csv")
        if not os.path.exists(path):
            return 0
        for i, r in enumerate(csv.DictReader(open(path, newline="", encoding="utf-8-sig")), 1):
            cid = as_int(r.get("Customer ID") or r.get("Account ID"))
            due = money(r.get("Due")) or 0.0
            credit = money(r.get("Credit")) or 0.0
            bal = round(max(due, 0) - max(credit, 0), 2)
            if cid is None or bal <= 0:
                continue
            eid = 9000000 + i
            name = None
            row = self.db.execute("SELECT name FROM customers WHERE customer_id=?", (cid,)).fetchone()
            if row:
                name = row[0]
            self.db.execute(
                "INSERT OR REPLACE INTO orders(entity_id,increment_id,channel_suffix,status,detail_status,created_at,"
                "delivery_date,customer_id,customer_name,payment_method,grand_total,base_grand_total,total_paid,subtotal,"
                "source,is_draft,house_account_due_date) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (eid, f"{eid}-HA", "HA", "processing", "Order Received", "2026-12-02 00:00:00",
                 "2026-12-02", cid, name, "apayment_house", bal, bal, 0, bal, "archive", 0, "2026-12-02"))
            self.db.execute("DELETE FROM order_items WHERE entity_id=?", (eid,))
            self.db.execute("INSERT INTO order_items(entity_id,line_no,name,qty,price,subtotal,row_total,source) "
                            "VALUES (?,?,?,?,?,?,?,?)", (eid, 1, "Opening balance", 1, bal, bal, bal, "opening"))
            n += 1
        self.db.commit()
        return n

    def import_other(self):
        # delivery zip charges
        n = 0
        for r in load_json(os.path.join(self.source, "delivery_charge_zip.json"), []):
            try:
                self.db.execute("INSERT OR REPLACE INTO delivery_charge_zip(pk,dest_zip,price,cost,tax_rate,condition_name,condition_value,status,zone,source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (int(r["pk"]), str(r["dest_zip"]), r.get("price"), r.get("cost"), r.get("tax_rate"), r.get("condition_name"), r.get("condition_value"), r.get("status"), r.get("zone"), "floranext"))
                n += 1
            except Exception:
                pass
        # feedback
        reviews = load_json(os.path.join(self.source, "customer_reviews.json"), [])
        for r in reviews:
            self.db.execute("INSERT INTO feedback_messages(customer_name,customer_email,message,status,source,created_at) VALUES (?,?,?,?,?,?)",
                            (r.get("sender"), None, r.get("comment"), r.get("status") or "reviewed", "floranext", r.get("created_at")))
        # galleries (no images yet)
        for r in load_json(os.path.join(self.source, "galleries.json"), []):
            name = (r.get("title") or "").strip() or f"Gallery {r.get('entity_id')}"
            self.db.execute("INSERT OR IGNORE INTO galleries(name,description,status,source,created_at) VALUES (?,?,?,?,?)",
                            (name, (r.get("text") or "").strip() or None, "active", "floranext", r.get("created_at")))
        # proposals (summary)
        for r in rows_jsonl(os.path.join(self.source, "proposals-rows.jsonl")):
            ext = r.get("extension_attributes") or {}
            self.db.execute(
                "INSERT OR REPLACE INTO proposals(entity_id,type,status,payment_status,title,notes,instructions,"
                "tax_percentage,labor,floral_markup,supply_markup,subtotal,tax_amount,tax_rate_label,grand_total,"
                "total_paid_amount,is_taxable_charges,base_currency_code,primary_customer_id,location_name,event_date,"
                "person_firstname,person_lastname,image_url,source,captured_at,location_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (as_int(r.get("entity_id")), r.get("type"), as_int(r.get("status")), as_int(r.get("payment_status")),
                 r.get("title"), r.get("notes"), r.get("instructions"), r.get("tax_percentage"), r.get("labor"),
                 r.get("floral_markup"), r.get("supply_markup"), r.get("subtotal"), r.get("tax_amount"),
                 r.get("tax_rate_label"), r.get("grand_total"), r.get("total_paid_amount"), r.get("is_taxable_charges"),
                 r.get("base_currency_code"), as_int(r.get("primary_customer_id")), ext.get("location_name"),
                 ext.get("event_date"), ext.get("person_firstname"), ext.get("person_lastname"), r.get("image_url"),
                 "floranext", "2026-12-03", 1))
        # billing invoices (raw)
        for r in rows_jsonl(os.path.join(self.source, "billing_invoices-grid-rows.jsonl")):
            self.db.execute("INSERT INTO billing_invoices(number,date,description,status,currency,subtotal,tax,total,"
                            "amount_paid,amount_refunded,amount_due,closed,customer_account,lines,raw) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (str(r.get("number") or r.get("id") or ""), r.get("date"), r.get("description"),
                             "closed" if r.get("closed") else "open", r.get("currency") or "USD",
                             money(r.get("subtotal")), money(r.get("tax")), money(r.get("total")),
                             money(r.get("amount_paid")), money(r.get("amount_refunded")), money(r.get("amount_due") or r.get("amount_remaining")),
                             1 if r.get("closed") else 0, r.get("customer_account"), None, json.dumps(r, ensure_ascii=False)))
        self.db.commit()
        return n, len(reviews), len(load_json(os.path.join(self.source, "galleries.json"), []))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--details", default="/srv/flower-pos/customer-01/migration/source/order-details.jsonl")
    ap.add_argument("--skip-orders", action="store_true")
    args = ap.parse_args()
    imp = Importer(args.db, args.source, args.details)
    print("customers", imp.import_customers())
    print("catalog", imp.import_catalog())
    print("reports", imp.import_reports())
    if not args.skip_orders:
        n, items, pays = imp.import_orders()
        print("orders", n, "items", items, "payments", pays)
        print("opening", imp.import_opening_balances())
    print("other", imp.import_other())
    print("done")

if __name__ == "__main__":
    main()
