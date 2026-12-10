#!/usr/bin/env python3
"""Paced, read-only Floranext capture for King William house-account reconciliation.
Pulls per-account unpaid invoices and payment history (the statement data) for all
accounts currently carrying a balance. Never writes Floranext."""
import json, random, re, time, urllib.parse, requests

OUT="/AI-Pool/floranext-export/kingwilliam"
RUN=f"{OUT}/recon-20261209"
BASE="https://app.floranext.com/kingwilliamflorist_com/admin/"
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
GRID_KEY="42cded40ae8c051e8eb12973bf34c924dc541ea68cfea40922fa590844b9fdb1"

def session():
    st=json.load(open(f"{OUT}/session.json"))
    s=requests.Session()
    for c in st["cookies"]:
        if c["domain"].endswith("floranext.com"):
            s.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
    s.headers.update({"User-Agent":UA,"Referer":BASE})
    return s

def pace():
    time.sleep(random.uniform(1.2,2.3))

def render(s, ns, href, bd, eid):
    items=[]; current=1
    while True:
        q=(f"namespace={ns}&back_data={bd}&entity_id={eid}"
           f"&paging%5BpageSize%5D=100&paging%5Bcurrent%5D={current}&isAjax=true")
        r=s.get(f"{BASE}mui/index/render/key/{GRID_KEY}/?{q}", timeout=90,
                headers={"Accept":"application/json","X-Requested-With":"XMLHttpRequest","Referer":href})
        if r.status_code!=200:
            raise RuntimeError(f"{ns} {r.status_code}: {r.text[:200]}")
        d=r.json(); got=d.get("items") or []
        items.extend(got)
        total=d.get("totalRecords") or 0
        if len(items)>=total or not got: break
        current+=1; pace()
    return items

def main():
    s=session()
    pace()
    r=s.get(BASE, timeout=90)
    st=json.load(open(f"{OUT}/session.json"))
    now={c.name:c for c in s.cookies}; changed=False
    for c in st["cookies"]:
        live=now.get(c["name"])
        if live and live.value!=c["value"]:
            c["value"]=live.value; c["expires"]=live.expires if live.expires else -1; changed=True
    if changed: json.dump(st, open(f"{OUT}/session.json","w"), indent=1)
    print("dashboard", r.status_code, "login-form", "#login-form" in r.text[:5000], "cookies-refreshed", changed)

    # account grid
    pace()
    rows=[]; current=1
    while True:
        url=(f"{BASE}mui/index/render/key/{GRID_KEY}/?namespace=houseaccount_listing&filter=date&list_type=balance"
             f"&date_to={urllib.parse.quote('12/09/2026')}&sorting%5Bfield%5D=firstname&sorting%5Bdirection%5D=asc"
             f"&paging%5BpageSize%5D=100&paging%5Bcurrent%5D={current}&isAjax=true")
        rr=s.get(url, timeout=90, headers={"Accept":"application/json","X-Requested-With":"XMLHttpRequest"})
        d=rr.json(); got=d.get("items") or []; rows.extend(got)
        total=d.get("totalRecords") or 0
        if len(rows)>=total or not got: break
        current+=1; pace()
    print("accounts", len(rows), "total", round(sum(float((x.get('outstanding') or '$0').replace('$','').replace(',','')) for x in rows),2))
    json.dump(rows, open(f"{RUN}/houseaccount_grid.json","w"), indent=1)

    dataset=[]
    for i,row in enumerate(rows,1):
        href=row["actions"]["edit"]["href"]
        m=re.search(r"back_data/([^/]+)/entity_id/(\d+)/key/([0-9a-f]+)/", href)
        bd,eid=m.group(1),m.group(2)
        rec={"entity_id":row.get("entity_id"),"customer_id":row.get("customer_id"),
             "name":((row.get("firstname") or '')+(row.get("lastname") or '')).strip(),
             "email":row.get("email"),"outstanding":row.get("outstanding"),
             "unpaid":[],"payments":[],"statement_url":href}
        try:
            rec["unpaid"]=render(s,"houseaccount_unpaid_listing",href,bd,eid); pace()
            rec["payments"]=render(s,"houseaccount_payments_listing",href,bd,eid)
        except Exception as exc:
            rec["error"]=str(exc)
            print(f"  {i}/{len(rows)} {rec['name']} ERROR {exc}")
        else:
            print(f"  {i}/{len(rows)} {rec['name']}: unpaid {len(rec['unpaid'])} remaining "
                  f"{round(sum(float(x.get('amount_remaining') or 0) for x in rec['unpaid']),2)} payments {len(rec['payments'])}")
        dataset.append(rec); pace()
    json.dump(dataset, open(f"{RUN}/floranext_recon_dataset.json","w"), indent=1)
    print("saved", len(dataset), "accounts")

if __name__=="__main__":
    main()
