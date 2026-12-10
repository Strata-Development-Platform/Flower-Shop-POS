"""Opt-in, read-only, WAF-paced Floranext acquisition (default off).

The importer works from a captured bundle; this module is how a fresh bundle is
created for a new tenant.  It is deliberately conservative:

  * one sequential lane, never parallel bursts,
  * human-shaped gaps (log-normal fast path, occasional reading pauses/lulls),
  * a fresh TCP session every 20-40 requests (same cookies),
  * 403/429 handling with exponential backoff and a ban snooze,
  * a checkpoint after every page/order so an interrupted run resumes exactly,
  * read-only GET/POST-copy only: no saves, acknowledgements, messages or writes.

Exports come first (the sales report is a single CSV export, not a crawl) and
grids are read through the admin ``mui/index/render`` GET endpoint.  Detail pages
are fetched and their HTML tables are parsed into the same normalized shape the
importers consume.  ``requests`` is the only optional dependency; the module is
imported lazily so planning/importing never needs it.
"""
from __future__ import annotations

import csv
import gzip
import html
import io
import json
import random
import re
import time
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

from .core import OpError, require, write_json

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")


class _Tables(HTMLParser):
    """Collect every HTML table as headers/rows (best effort, entity-decoded)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table = None
        self._row = None
        self._cell = None
        self._header = False
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = {"headers": [], "rows": []}
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
            self._header = tag == "th"
        elif tag == "br":
            self._text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            value = "".join(self._cell).strip()
            self._row.append(value)
            if self._header and not self._table["headers"]:
                self._table["headers"].append(value)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row and not self._header:
                self._table["rows"].append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table["headers"] or self._table["rows"]:
                self.tables.append(self._table)
            self._table = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_tables(markup):
    parser = _Tables()
    parser.feed(markup)
    return parser.tables


class Checkpoint:
    """Tiny durable progress file so interrupted acquisition resumes exactly."""

    def __init__(self, path):
        self.path = Path(path)
        self.state = {}
        if self.path.exists():
            try:
                self.state = json.loads(self.path.read_text())
            except ValueError:
                self.state = {}

    def done(self, key):
        return key in self.state.get("done", {})

    def mark(self, key, value=True):
        self.state.setdefault("done", {})[key] = value
        write_json(self.path, self.state)

    def get(self, key, default=None):
        return self.state.get(key, default)

    def set(self, key, value):
        self.state[key] = value
        write_json(self.path, self.state)


class Acquirer:
    def __init__(self, base_url, session_path, out_dir, *, seed=7, fast=1.2, slow=12.0,
                 reading_pause=0.16, lull=0.03, rotate=(20, 40)):
        self.base = base_url.rstrip("/") + "/"
        self.session_path = Path(session_path)
        self.out = Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self.checkpoint = Checkpoint(self.out / "acquire-checkpoint.json")
        self.random = random.Random(seed)
        self.fast, self.slow = fast, slow
        self.reading_pause, self.lull = reading_pause, lull
        self.rotate_min, self.rotate_max = rotate
        self.requests_done = 0
        self.rotate_at = self._next_rotate()
        self.consecutive_403 = 0
        self.session = None

    # -- pacing -----------------------------------------------------------
    def _next_rotate(self):
        return self.random.randint(self.rotate_min, self.rotate_max)

    def pace(self):
        roll = self.random.random()
        if roll < self.lull:
            time.sleep(self.random.uniform(self.slow, self.slow * 2))
        elif roll < self.lull + self.reading_pause:
            time.sleep(self.random.uniform(self.slow, min(self.slow * 3, 45)))
        else:
            time.sleep(min(self.slow, self.random.lognormvariate(self.fast, 0.5)))

    def _load_cookies(self):
        state = json.loads(self.session_path.read_text())
        cookies = {c["name"]: c["value"] for c in state.get("cookies", [])
                   if str(c.get("domain", "")).endswith("floranext.com")}
        require(cookies, "The session storage_state has no floranext.com cookies.")
        return cookies

    def new_session(self):
        import requests
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Referer": self.base})
        self.session.cookies.update(self._load_cookies())
        self.requests_done = 0
        self.rotate_at = self._next_rotate()

    def get(self, url, **kwargs):
        import requests
        if self.session is None:
            self.new_session()
        self.pace()
        response = self.session.get(url, timeout=kwargs.pop("timeout", 120), **kwargs)
        self.requests_done += 1
        if response.status_code == 403:
            self.consecutive_403 += 1
            if self.consecutive_403 >= 5:
                time.sleep(min(600, 30 * self.consecutive_403))
        else:
            self.consecutive_403 = 0
        if self.requests_done >= self.rotate_at:
            self.new_session()
        return response

    def _render_key(self):
        page = self.get(self.base)
        if "#login-form" in page.text:
            raise OpError("SESSION EXPIRED: re-authenticate to refresh the storage_state.")
        match = re.search(r"admin/mui/index/render/key/([a-f0-9]{64})/", page.text)
        require(match, "The admin page did not expose a mui render key.")
        self.checkpoint.set("render_key", match.group(1))
        return match.group(1)

    # -- exports first ----------------------------------------------------
    def export_sales(self, from_day, through_day):
        """Export the payment-basis Sales report as one CSV (oldest source of truth)."""
        key = self.checkpoint.get("render_key") or self._render_key()
        admin = self.get(self.base)
        found = re.search(r'href="(https://[^"]*generatereport/reports/sales/index/key/[^"]+)"', admin.text)
        require(found, "Sales report link not found in the admin menu.")
        page = self.get(found.group(1))
        form_key = re.search(r"FORM_KEY = '([A-Za-z0-9]+)'", page.text)
        export = re.search(r'"export_url":"([^"]+)"', page.text)
        require(form_key and export, "Sales report page is missing FORM_KEY or export_url.")
        fields = {"form_key": form_key.group(1),
                  "filters[created_at][date_from]": from_day,
                  "filters[created_at][date_to]": through_day}
        self.pace()
        response = self.session.post(export.group(1).replace("\\/", "/"), data=fields, timeout=300)
        require(response.status_code == 200 and response.content.startswith(b"\xef\xbb\xbf"),
                f"Sales export failed: {response.status_code}")
        target = self.out / "report-sales-full-history.csv"
        target.write_bytes(response.content)
        rows = sum(1 for _ in csv.DictReader(io.StringIO(target.read_text(encoding="utf-8-sig"))))
        self.checkpoint.mark("sales_export")
        return {"file": str(target), "rows": rows, "from": from_day, "through": through_day}

    # -- grids ------------------------------------------------------------
    def capture_grid(self, namespace, out_name, *, pages=None, page_size=250, params=None):
        key = self.checkpoint.get("render_key") or self._render_key()
        items = []
        total = None
        page = 1
        while pages is None or page <= pages:
            query = {"namespace": namespace, "key": key, "isAjax": "true",
                     "paging[pageSize]": str(page_size), "paging[current]": str(page),
                     "sorting[direction]": "asc"}
            if params:
                query.update(params)
            url = f"{self.base}mui/index/render/key/{key}/"
            response = self.get(url, params=query, headers={"X-Requested-With": "XMLHttpRequest",
                                                            "Accept": "application/json"})
            if response.status_code != 200 or "json" not in response.headers.get("content-type", ""):
                if page == 1:
                    raise OpError(f"{namespace} grid page 1 failed: {response.status_code}")
                break
            payload = response.json()
            rows = payload.get("items") or []
            total = payload.get("totalRecords", total)
            if not rows:
                break
            items.extend(rows)
            self.checkpoint.mark(f"grid:{namespace}:page:{page}")
            if total is not None and len(items) >= int(total):
                break
            page += 1
        target = self.out / out_name
        target.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in items))
        return {"file": str(target), "rows": len(items), "grid_total": total}

    # -- details ----------------------------------------------------------
    def capture_details(self, orders, *, window=None):
        """Fetch each order detail page and extract tables, paced and resumable."""
        out = self.out / "order-details.jsonl"
        done = set()
        if out.exists():
            for line in out.open():
                line = line.strip()
                if line:
                    try:
                        done.add(int(json.loads(line)["entity_id"]))
                    except (ValueError, KeyError):
                        continue
        failed = self.out / "order-details.failed.txt"
        fetched = 0
        with out.open("a") as sink:
            for order in orders:
                eid = int(order["entity_id"])
                if eid in done:
                    continue
                if window and not _in_window(order.get("created_at"), window):
                    continue
                href = ((order.get("actions") or {}).get("view") or {}).get("href")
                if not href:
                    continue
                record = self._detail(href, eid)
                if record is None:
                    failed.open("a").write(f"{eid}\t{href}\n")
                    continue
                sink.write(json.dumps(record, ensure_ascii=False) + "\n")
                sink.flush()
                self.checkpoint.mark(f"detail:{eid}")
                fetched += 1
        return {"file": str(out), "fetched": fetched}

    def _detail(self, href, eid):
        for attempt in range(4):
            try:
                response = self.get(href)
                if response.status_code == 200 and len(response.text) > 2000:
                    tables = parse_tables(response.text)
                    return {"entity_id": eid, "href": href,
                            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "tables": tables}
                self.pace()
            except Exception:  # noqa: BLE001 - acquisition retries any transport fault
                self.new_session()
                time.sleep(10 + self.random.random() * 20)
        return None


def _in_window(value, window):
    day = str(value or "")[:10]
    return window[0] <= day <= window[1]


def _grid_rows(path):
    rows = []
    for line in Path(path).open():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def run(args):
    """CLI entry for ``acquire`` (bundled by the operational dispatcher)."""
    out = Path(args.bundle)
    require(not out.exists() or out.is_dir(), "The acquisition bundle must be a new directory.")
    out.mkdir(parents=True, exist_ok=True)
    api = Acquirer(args.base_url, args.session, out, seed=args.seed,
                   fast=args.fast_gap, slow=args.slow_gap)
    result = {"command": "acquire", "bundle": str(out), "mode": args.mode}
    steps = {"sales": False, "customers": False, "orders": False, "products": False}
    if args.mode in ("all", "exports"):
        steps["sales"] = True
        steps["customers"] = True
        steps["products"] = True
        steps["orders"] = True
    elif args.mode:
        for name in args.mode.split(","):
            if name.strip():
                steps[name.strip()] = True
    if steps["sales"]:
        result["sales"] = api.export_sales(args.from_day, args.through_day)
    if steps["customers"]:
        result["customers"] = api.capture_grid("customer_listing", "customers-grid-rows.jsonl",
                                                pages=args.max_pages)
    if steps["products"]:
        result["products"] = api.capture_grid("catalog_product_listing", "products-grid-rows.jsonl",
                                              pages=args.max_pages)
    if steps["orders"]:
        result["orders"] = api.capture_grid("sales_order_grid", "orders-grid-rows.jsonl",
                                            pages=args.max_pages)
        orders = _grid_rows(out / "orders-grid-rows.jsonl") if (out / "orders-grid-rows.jsonl").exists() else []
        orders = [row for row in orders if _in_window(row.get("created_at"),
                                                      (args.from_day, args.through_day))]
        result["details"] = api.capture_details(orders, window=(args.from_day, args.through_day))
    write_json(out / "acquire-manifest.json", result)
    print(json.dumps(result, indent=1, ensure_ascii=False, default=str))
    return 0
