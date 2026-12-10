#!/usr/bin/env python3
"""Export the product catalog (product_listing grid) for SKU/category joins."""
import json, os, re, requests, time

ROOT = "/AI-Pool/floranext-export/raw"
BASE = "https://pos.floranext.com/thegardengateflowershop_com/admin/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"

def log(m): print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)

def main():
    s = json.load(open(os.path.join(ROOT, "session.json")))
    sess = requests.Session()
    sess.cookies.update({c["name"]: c["value"] for c in s["cookies"] if c["domain"].endswith("floranext.com")})
    sess.headers.update({"User-Agent": UA, "Accept": "application/json", "Referer": BASE})
    for attempt in range(5):
        r = sess.get(BASE, timeout=60)
        h = r.text
        if r.status_code == 200 and "FORM_KEY" in h:
            break
        log(f"dashboard fetch attempt {attempt+1}: status {r.status_code} len {len(h)} - backing off")
        time.sleep(10 + attempt * 10)
    fk = re.search(r"FORM_KEY = '([A-Za-z0-9]+)'", h).group(1)
    key = re.search(r"admin/mui/index/render/key/([a-f0-9]{64})/", h).group(1)
    url = BASE + f"mui/index/render/key/{key}/"
    rows, page = [], 1
    while True:
        d = {"namespace": "product_listing", "paging[pageSize]": "500", "paging[current]": str(page),
             "keywordUpdated": "false", "form_key": fk, "isAjax": "true"}
        j = sess.get(url, params=d, timeout=120).json()
        items = j.get("items", [])
        total = j.get("totalRecords", 0)
        rows.extend(items)
        log(f"catalog page {page}: {len(items)} rows (total {total})")
        if not items or page * 500 >= total:
            break
        page += 1
        time.sleep(1)
    slim = [{"sku": p.get("sku"), "name": (p.get("name") or "").strip(), "price": p.get("price"),
             "cost": p.get("cost_goods"), "subtype": p.get("subtype"),
             "category": p.get("product_category") or p.get("reporting_category"),
             "id": p.get("entity_id")} for p in rows]
    json.dump(slim, open(os.path.join(ROOT, "catalog.json"), "w"), indent=1)
    log(f"saved catalog.json: {len(slim)} products")

if __name__ == "__main__":
    main()
