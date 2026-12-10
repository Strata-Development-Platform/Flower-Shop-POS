#!/usr/bin/env python3
"""Export the Floranext Sales report (payment basis) as CSV over the full history.

Discovers the current report page key from the admin menu each run, then posts
the export form with the requested date window. Output is the single source for
the POS imported-payment activity.
"""
import json
import re
import sys
import time
from datetime import date, datetime
from io import StringIO
import csv

import requests

ROOT = "/AI-Pool/floranext-export/raw"
BASE = "https://pos.floranext.com/thegardengateflowershop_com/admin/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
START = "2017-11-06"
OUT = f"{ROOT}/report-sales-latest.csv"


def log(message):
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def session():
    state = json.load(open(f"{ROOT}/session.json"))
    sess = requests.Session()
    sess.cookies.update({c["name"]: c["value"] for c in state["cookies"]
                         if c["domain"].endswith("floranext.com")})
    sess.headers.update({"User-Agent": UA, "Referer": BASE})
    return sess


def report_page(sess):
    menu = sess.get(BASE, timeout=60)
    if "#login-form" in menu.text:
        raise SystemExit("SESSION EXPIRED: run `floranext-sync --login` to re-authenticate.")
    found = re.search(r'href="(https://[^"]*generatereport/reports/sales/index/key/[^"]+)"', menu.text)
    if not found:
        raise SystemExit("Sales report link not found in the admin menu.")
    page = sess.get(found.group(1), timeout=90)
    if page.status_code != 200:
        raise SystemExit(f"Sales report page returned {page.status_code}.")
    return page.text


def main():
    until = date.today().isoformat()
    sess = session()
    html = report_page(sess)
    form_key = re.search(r"FORM_KEY = '([A-Za-z0-9]+)'", html)
    export = re.search(r'"export_url":"([^"]+)"', html)
    if not form_key or not export:
        raise SystemExit("Sales report page is missing FORM_KEY or export_url.")
    fields = {
        "form_key": form_key.group(1),
        "filters[created_at][date_from]": START,
        "filters[created_at][date_to]": until,
    }
    time.sleep(1.2)
    response = sess.post(export.group(1).replace("\\/", "/"), data=fields, timeout=300)
    body = response.content
    if response.status_code != 200 or not body.startswith(b'\xef\xbb\xbf"Order #"'):
        raise SystemExit(f"Sales export failed: {response.status_code} {response.headers.get('content-type')} "
                         f"{body[:120]!r}")
    open(OUT, "wb").write(body)
    text = body.decode("utf-8-sig")
    rows = list(csv.DictReader(StringIO(text)))
    span = []
    for row in rows:
        try:
            span.append(datetime.strptime((row.get("Order Date") or "").strip(), "%b %d, %Y").date())
        except ValueError:
            continue
    print(json.dumps({"saved": OUT, "bytes": len(body), "rows": len(rows),
                      "from_requested": START, "through_requested": until,
                      "first_order_date": min(span).isoformat() if span else None,
                      "last_order_date": max(span).isoformat() if span else None}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
