#!/usr/bin/env python3
"""Export the King William Sales Report three times, once per POS store.

Sets the report Store filter (filters[pos_store]) and uses Actions -> Export
directly (the export collects the form's current filters). Human-paced.
"""
import json, os, random, time
from playwright.sync_api import sync_playwright

OUT = "/AI-Pool/floranext-export/kingwilliam"
SESSION = f"{OUT}/session.json"
DEST = f"{OUT}/exports"
MENU = json.load(open(f"{OUT}/menu-fresh.json"))
PAGE = MENU["Sales Report"]
FROM, TO = "01/01/2018", "12/03/2026"
PASSES = [
    ("WP Store", "1", f"{DEST}/report-sales-store-wp.csv"),
    ("KWF Central", "2", f"{DEST}/report-sales-store-kwf.csv"),
    ("Unassigned", "no_stores", f"{DEST}/report-sales-store-unassigned.csv"),
]

def count_rows(path):
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        return max(0, sum(1 for _ in f) - 1)

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

with sync_playwright() as p:
    b = p.chromium.launch(headless=False, args=["--disable-blink-features=AutomationControlled"])
    ctx = b.new_context(storage_state=SESSION, locale="en-US", timezone_id="America/New_York",
                        viewport={"width": 1440, "height": 900}, accept_downloads=True)
    pg = ctx.new_page()
    pg.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined});")
    for label, value, path in PASSES:
        log(f"== {label} ({value})")
        pg.goto(PAGE, timeout=90000)
        pg.wait_for_load_state("load", timeout=60000)
        time.sleep(random.uniform(2.5, 4.5))
        if "#login-form" in pg.content()[:200000]:
            log("WARNING: login form present (session may be expiring)")
        pg.fill('input[name="filters[created_at][date_from]"]', FROM)
        pg.fill('input[name="filters[created_at][date_to]"]', TO)
        pg.dispatch_event('input[name="filters[created_at][date_to]"]', 'change')
        time.sleep(0.8)
        chosen = pg.eval_on_selector('select[name="filters[pos_store]"]', 'e => e.value')
        pg.select_option('select[name="filters[pos_store]"]', value)
        time.sleep(0.8)
        now = pg.eval_on_selector('select[name="filters[pos_store]"]', 'e => e.value')
        log(f"store select {chosen!r} -> {now!r}")
        clicked = False
        for attempt in range(3):
            try:
                pg.click('button[data-ui-id="actions-button-dropdown"]', timeout=20000)
                clicked = True
                break
            except Exception as exc:
                log(f"actions click try{attempt+1}: {repr(exc)[:160]}")
                time.sleep(1.5)
        if not clicked:
            pg.screenshot(path=f"{OUT}/shots/store-export-actions-{value}.png")
        time.sleep(0.8)
        try:
            with pg.expect_download(timeout=600000) as dl:
                pg.locator("span#export").first.click(timeout=30000)
            d = dl.value
            d.save_as(path)
            size = os.path.getsize(path)
            rows = count_rows(path)
            head = open(path, encoding="utf-8-sig", errors="replace").readline()[:40]
            log(json.dumps({"store": label, "value": value, "saved": path, "bytes": size,
                            "rows": rows, "header": head}))
        except Exception as exc:
            log(f"export failed {label}: {repr(exc)[:400]}")
            pg.screenshot(path=f"{OUT}/shots/store-export-fail-{value}.png")
        time.sleep(random.uniform(2, 4))
    b.close()
