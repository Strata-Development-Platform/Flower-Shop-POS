#!/usr/bin/env python3
"""Parse order detail pages + archived print views into normalized JSON (v6).

Per order merges:
  - detail page: delivery date/instructions, status flow, notes, addresses,
    online payment lines, FSN, staff
  - print invoice: item descriptions + variants, labelled totals, payment
    method, order type, occasion, card message, FSN
  - catalog.json: SKU join by product name
Outputs raw/normalized/orders/order-{id}.json (resumable).
"""
import gzip, json, os, re, glob, html, time

ROOT = "/AI-Pool/floranext-export/raw"
DET = os.path.join(ROOT, "details")
PRT = os.path.join(ROOT, "prints")
NORM = os.path.join(ROOT, "normalized", "orders")
MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"

CAT = {}
try:
    for p in json.load(open(os.path.join(ROOT, "catalog.json"))):
        key = re.sub(r"[^a-z0-9]", "", (p.get("name") or "").lower())
        if key:
            CAT[key] = p
except FileNotFoundError:
    pass

def log(m): print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)

def clean(s):
    s = re.sub(r"<[^>]+>", "\n", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", s).strip()

def info_table(t):
    i = t.find("order-information-table")
    if i < 0: return {}
    out = {}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t[i:i + 20000], re.S):
        m = re.search(r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>", tr, re.S)
        if m:
            k = re.sub(r"\s+", " ", clean(m.group(1))).strip()
            v = re.sub(r"\s+", " ", clean(m.group(2))).strip()
            if k and k not in out: out[k] = v[:1500]
    return out

def detail_items(t):
    """Items from the detail page: (raw product cell, reporting category, numbers)."""
    i = t.find('edit-order-table">')
    if i < 0: return []
    seg = t[max(0, i - 400):t.find("</table>", i) + 10] if t.find("</table>", i) > 0 else ""
    items = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", seg, re.S):
        cells = re.findall(r"<td[^>]*class=\"(col-[^\"]*)\"[^>]*>(.*?)</td>", tr, re.S)
        if len(cells) < 8: continue
        get = {c.split()[0]: b for c, b in cells}
        prod_raw = clean(get.get("col-product", ""))
        name = re.sub(r"^Item\b\s*", "", prod_raw).strip()
        cat = clean(get.get("col-reporting-category", ""))
        items.append({
            "name": name, "category": cat if cat and cat != name else cat,
            "price": clean(get.get("col-price", "")), "qty": clean(get.get("col-ordered-qty", "")),
            "subtotal": clean(get.get("col-subtotal", "")), "tax": clean(get.get("col-tax-amount", "")),
            "discount": clean(get.get("col-discont", "")), "row_total": clean(get.get("col-total", "")),
        })
    return items

def invoice_items(h):
    """Items from the print invoice: description column + variant lines + item id."""
    i = h.find('order-items-table')
    if i < 0: return []
    seg = h[i:h.find("</table>", i) + 10]
    items = []
    for tr in re.findall(r'<tr class="order-item">(.*?)</tr>', seg, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        if not cells: continue
        prod_cell = cells[0] if cells else ""
        m = re.search(r"ID:\s*([^<\n]+)", prod_cell)
        pid = m.group(1).strip() if m else ""
        desc = clean(cells[1]) if len(cells) > 1 else ""
        variant = ""
        vm = re.search(r"Product:\s*\$[\d,.]+\s*-\s*(.+)", desc)
        if vm:
            variant = vm.group(1).strip()
        items.append({"name": desc, "product_id": pid, "variant": variant})
    return items

def invoice_totals(h):
    out = {}
    i = h.find("order-totals-table")
    if i < 0: return out
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h[i:i + 6000], re.S):
        m = re.search(r'class="label">([^<:].*?):?\s*</td>\s*<td class="value">([^<]*)</td>', tr, re.S)
        if not m:
            m2 = re.search(r'<td class="label">([^<]+)</td>\s*<td class="value">([^<]+)</td>', tr, re.S)
            if m2:
                out[re.sub(r"\s+", " ", clean(m2.group(1))).strip(" :")] = clean(m2.group(2)).replace("$", "")
            continue
        out[re.sub(r"\s+", " ", clean(m.group(1))).strip(" :")] = clean(m.group(2)).replace("$", "")
    return out

def select_value(t, label):
    """Detail info table: current value of a <select> (status/designer)."""
    i = t.find(">" + label + "<")
    if i < 0: i = t.find(label)
    if i < 0: return ""
    td = t[i:i + 6000]
    m = re.search(r'<option[^>]*selected[^>]*>([^<]+)</option>', td)
    if not m:
        m = re.search(r'<option[^>]*>([^<]+)</option>', td)
    return re.sub(r"\s+", " ", clean(m.group(1))).strip() if m else ""

def inv_line(h, label, maxlen=300):
    """'Label: value' line inside the print invoice."""
    m = re.search(re.escape(label) + r":\s*(.*?)</div>", h, re.S)
    if not m: return ""
    return re.sub(r"\s+", " ", clean(m.group(1)))[:maxlen]

def address(t, kind):
    cls = "order-billing-address" if kind == "sender" else "order-shipping-address"
    i = t.find(cls)
    if i < 0: return {}
    m = re.search(r"<address[^>]*>(.*?)</address>", t[i:i + 6000], re.S)
    if not m: return {}
    raw = m.group(1)
    email = ""
    me = re.search(r"mailto:([^\"'<\s]+)", raw)
    if me: email = me.group(1)
    lines = [clean(x) for x in re.split(r"<br\s*/?>", raw) if clean(x)]
    lines = [l for l in lines if l != email]
    return {"lines": lines[:8], "email": email, "text": re.sub(r"\s+", " ", clean(raw))[:400]}

def notes(t):
    i = t.find("Notes for this Order")
    if i < 0: return []
    seg = clean(t[i:i + 60000])
    pat = rf"({MONTHS} \d{{1,2}}, \d{{4}})\s*\n?([\d:]+ [AP]M)\s+(Store Note|Email Note to Customer|Email Note|Customer Notification|System)?\s*(.*?)(?=(?:{MONTHS} \d{{1,2}}, \d{{4}})\s*[\d:]+ [AP]M|$)"
    out = []
    for m in re.finditer(pat, seg, re.S):
        d, tm, kind, txt = m.groups()
        kind = (kind or "Note").strip()
        txt = re.sub(r"This note will be visible to the store owner\. It will not be seen by the customer\.", "", txt or "")
        txt = re.sub(r"^Comment\s*", "", txt or "").strip()
        txt = re.sub(r"\s+", " ", txt).strip()
        if txt: out.append({"ts": f"{d} {tm}", "kind": kind, "text": txt[:400]})
    return out[:40]

def parse(oid):
    rec = {"entity_id": oid}
    dfn = os.path.join(DET, f"order-{oid}.html.gz")
    t = ""
    if os.path.exists(dfn):
        with gzip.open(dfn, "rt", errors="replace") as f:
            h = f.read()
        t = re.sub(r"<script.*?</script>", "", h, flags=re.S)
        t = re.sub(r"<style.*?</style>", "", t, flags=re.S)
    head = clean(t[:9000])
    m = re.search(r"#(\d+)\s*-\s*([^#<]+?)\s*-\s*((?:%s) \d{1,2}, \d{4})" % MONTHS, head)
    if m:
        rec["increment_id"], rec["customer"], rec["order_date_disp"] = m.group(1), m.group(2).strip(), m.group(3)

    info = info_table(t)
    rec["order_status"] = ""
    rec["delivery_date"] = info.get("Delivery Date", "")
    rec["delivery_instructions"] = info.get("Delivery Instructions", "")
    rec["order_type"] = info.get("Order Type", "")
    rec["employee"] = info.get("Employee", "")
    rec["designer"] = select_value(t, "Designer")
    rec["ticket_printed"] = select_value(t, "Ticket Printed")
    rec["printed_on"] = info.get("Printed On", "")
    rec["cash_amount"] = info.get("Cash", "")

    rec["sender"] = address(t, "sender")
    rec["recipient"] = address(t, "recipient")
    rec["card_message_detail"] = ""
    i = t.find("order-card-message")
    if i >= 0:
        mm = re.search(r"Card Message\s*(?:Edit\s*)?(.*?)(?:Occasion\b|Completed Product\b|$)", clean(t[i:i + 12000]), re.S)
        if mm: rec["card_message_detail"] = re.sub(r"\s+", " ", mm.group(1)).strip()[:1200]
    rec["notes"] = notes(t)
    rec["payments_online"] = [re.sub(r"\s+", " ", clean(x)) for x in
                              re.findall(r"(?:Captured|Refunded) amount of \$[\d,.]+(?: online)?", t)]
    m = re.search(r"FSN Order Number\s+([\w\-]+)", clean(t)); rec["fsn_number"] = m and m.group(1)
    m = re.search(r"FSN Order Status\s+([A-Za-z ]{3,40}?)(?:Address Information|FSN Order Number|$)", clean(t)); rec["fsn_status"] = m and m.group(1).strip()

    # ---- print invoice overlay (authoritative items + totals + payment) ----
    inv = os.path.join(PRT, f"{oid}-invoice.html.gz")
    inv_html = ""
    if os.path.exists(inv):
        with gzip.open(inv, "rt", errors="replace") as f:
            inv_html = f.read()
        inv_items = invoice_items(inv_html)
        det_items = detail_items(t)
        merged = []
        for k in range(max(len(inv_items), len(det_items))):
            iv = inv_items[k] if k < len(inv_items) else {}
            dt = det_items[k] if k < len(det_items) else {}
            name = iv.get("name") or dt.get("name", "")
            name = re.sub(r"\s*Product:\s*\$[\d,.]+\s*-\s*.*$", "", name, flags=re.S).strip()
            key = re.sub(r"[^a-z0-9]", "", name.lower())
            catp = CAT.get(key)
            merged.append({
                "name": name or dt.get("name", ""),
                "variant": iv.get("variant", ""),
                "product_id": iv.get("product_id", ""),
                "sku": (catp or {}).get("sku", ""),
                "catalog_price": (catp or {}).get("price", ""),
                "category": dt.get("category", ""),
                "price": dt.get("price", ""), "qty": dt.get("qty", ""),
                "subtotal": dt.get("subtotal", ""), "tax": dt.get("tax", ""),
                "discount": dt.get("discount", ""), "row_total": dt.get("row_total", ""),
            })
        rec["items"] = merged
        tot = invoice_totals(inv_html)
        pm = re.search(r'class="payment-method">([^<]*)<', inv_html)
        rec["payment_method_print"] = clean(pm.group(1)) if pm else ""
        st = inv_line(inv_html, "Order Status")
        if st: rec["order_status"] = st
        di = inv_line(inv_html, "Delivery Instructions", 400)
        if di and not rec["delivery_instructions"]:
            rec["delivery_instructions"] = di
        cm = inv_line(inv_html, "Card Message", 600)
        occ = inv_line(inv_html, "Occasion")
        ot = inv_line(inv_html, "Order Type")
        if cm and not rec["card_message_detail"]: rec["card_message_detail"] = cm
        if occ: rec["occasion"] = occ
        if ot and not rec["order_type"]: rec["order_type"] = ot
        fs = inv_line(inv_html, "FSN Order Status")
        fn2 = inv_line(inv_html, "FSN Order Number")
        if fs: rec["fsn_status"] = fs
        if fn2: rec["fsn_number"] = fn2.split()[0]
        if not tot:
            # newer invoice prints omit the totals table (seen from 2026-11-06):
            # fall back to the detail-page subtotal table
            i = t.find("order-subtotal-table")
            if i >= 0:
                for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t[i:i + 8000], re.S):
                    m = re.search(r'class="label"[^>]*>(?:\s*<strong>)?\s*([A-Za-z ]{3,30})\s*(?:</strong>)?\s*</td>\s*<td[^>]*>.*?\$([\d,]+\.\d\d)', tr, re.S)
                    if m:
                        k = re.sub(r"\s+", " ", m.group(1)).strip()
                        if k not in tot: tot[k] = m.group(2).replace(",", "")
        rec["totals"] = tot
    else:
        rec["items"] = detail_items(t)
        # detail-page subtotal table as fallback (invoice not yet archived)
        i = t.find("order-subtotal-table")
        tot = {}
        if i >= 0:
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", t[i:i + 8000], re.S):
                m = re.search(r'class="label"[^>]*>(?:\s*<strong>)?\s*([A-Za-z ]{3,30})\s*(?:</strong>)?\s*</td>\s*<td[^>]*>.*?\$([\d,]+\.\d\d)', tr, re.S)
                if m:
                    k = re.sub(r"\s+", " ", m.group(1)).strip()
                    if k not in tot: tot[k] = m.group(2).replace(",", "")
        rec["totals"] = tot

    if not rec.get("order_status"):
        rec["order_status"] = select_value(t, "Order Status")
    # ticket view: card message + delivery date fallback
    tkt = os.path.join(PRT, f"{oid}-ticket.html.gz")
    if os.path.exists(tkt):
        with gzip.open(tkt, "rt", errors="replace") as f:
            th = f.read()
        if not rec.get("card_message_detail"):
            m = re.search(r'class="card_message"[^>]*>(.*?)</', th, re.S)
            if m: rec["card_message_detail"] = re.sub(r"\s+", " ", clean(m.group(1))).strip()[:1200]
        rec["has_ticket"] = True
    rec["has_invoice"] = os.path.exists(inv)
    rec["has_workorder"] = os.path.exists(os.path.join(PRT, f"{oid}-workorder.html.gz"))
    return rec

def main():
    os.makedirs(NORM, exist_ok=True)
    files = sorted(glob.glob(os.path.join(DET, "order-*.html.gz")))
    log(f"detail files: {len(files)}")
    done = skipped = errs = 0
    t0 = time.time()
    for fn in files:
        oid = re.search(r"order-(\d+)\.html\.gz", fn).group(1)
        out = os.path.join(NORM, f"order-{oid}.json")
        if os.path.exists(out): skipped += 1; continue
        try:
            json.dump(parse(oid), open(out, "w"))
            done += 1
            if done % 500 == 0:
                rate = done / (time.time() - t0)
                log(f"parsed {done} ({rate:.0f}/s), {skipped} skipped")
        except Exception as e:
            errs += 1
            if errs < 6: log(f"ERR {oid}: {e}")
    log(f"parsed {done}, skipped {skipped}, errors {errs}")

if __name__ == "__main__":
    main()
