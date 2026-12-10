#!/usr/bin/env python3
"""Capture the newest Floranext customer-grid profiles for the POS customer sync.

The customer listing grid only answers on the GET form of mui/index/render
(POST returns 500 on their side). Fetches the newest pages and stores the rows
as JSON; the POS upserts them idempotently.
"""
import json
import re
import sys
import time

import requests

ROOT = "/AI-Pool/floranext-export/raw"
BASE = "https://pos.floranext.com/thegardengateflowershop_com/admin/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
PAGES = 4
PAGE_SIZE = 250
OUT = f"{ROOT}/customers-grid.json"


def main():
    state = json.load(open(f"{ROOT}/session.json"))
    sess = requests.Session()
    sess.cookies.update({c["name"]: c["value"] for c in state["cookies"]
                         if c["domain"].endswith("floranext.com")})
    sess.headers.update({"User-Agent": UA, "Referer": BASE})
    menu = sess.get(BASE, timeout=60)
    if "#login-form" in menu.text:
        raise SystemExit("SESSION EXPIRED: run `floranext-sync --login` to re-authenticate.")
    key = re.search(r"admin/mui/index/render/key/([a-f0-9]{64})/", menu.text)
    if not key:
        raise SystemExit("Render key not found on the admin page.")
    items, total = [], None
    for page in range(1, PAGES + 1):
        params = {"namespace": "customer_listing", "key": key.group(1), "isAjax": "true",
                  "paging[pageSize]": str(PAGE_SIZE), "paging[current]": str(page),
                  "sorting[field]": "entity_id", "sorting[direction]": "desc",
                  "keywordUpdated": "false"}
        time.sleep(1.2)
        response = sess.get(BASE + f"mui/index/render/key/{key.group(1)}/", params=params, timeout=120,
                            headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json",
                                     "Referer": BASE})
        if response.status_code != 200 or "json" not in response.headers.get("content-type", ""):
            if page == 1:
                raise SystemExit(f"Customer grid page 1 failed: {response.status_code} {response.text[:120]}")
            break
        payload = response.json()
        rows = payload.get("items") or []
        total = payload.get("totalRecords", total)
        if not rows:
            break
        items.extend(rows)
        if len(items) >= int(total or 0):
            break
    ids = [int(x["entity_id"]) for x in items if str(x.get("entity_id", "")).isdigit()]
    json.dump(items, open(OUT, "w"))
    print(json.dumps({"saved": OUT, "rows": len(items), "grid_total": total,
                      "newest_id": max(ids) if ids else None,
                      "oldest_id": min(ids) if ids else None}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
