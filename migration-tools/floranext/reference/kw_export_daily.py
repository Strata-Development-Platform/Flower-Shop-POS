#!/usr/bin/env python3
"""Native Daily Sales Report export (Actions -> Export) with full-history window."""
import json, os, time
from playwright.sync_api import sync_playwright
OUT="/AI-Pool/floranext-export/kingwilliam"; SESSION=f"{OUT}/session.json"
PAGE=json.load(open(f"{OUT}/survey-Daily-Sales-Report.json"))["url"]
FROM, TO = "08/01/2023", "12/02/2026"
with sync_playwright() as p:
    b=p.chromium.launch(headless=False,args=["--disable-blink-features=AutomationControlled"])
    ctx=b.new_context(storage_state=SESSION, locale="en-US", timezone_id="America/New_York",
                      viewport={"width":1440,"height":900}, accept_downloads=True)
    pg=ctx.new_page(); pg.goto(PAGE,timeout=60000); time.sleep(4)
    try:
        pg.fill('input[name="filters[created_at][date_from]"]', FROM)
        pg.fill('input[name="filters[created_at][date_to]"]', TO)
        pg.dispatch_event('input[name="filters[created_at][date_to]"]', 'change')
    except Exception as exc:
        print("date fill failed:", repr(exc)[:160])
    time.sleep(0.8)
    try:
        pg.click('button[data-ui-id="actions-button-dropdown"]'); time.sleep(0.6)
        print("menu:", [t.strip()[:20] for t in pg.locator("ul[data-ui-id='actions-button-dropdown-menu'] span").all_text_contents()])
        with pg.expect_download(timeout=240000) as dl:
            pg.click("span#export")
        d=dl.value; path=f"{OUT}/exports/report-daily-sales-full-history.csv"; d.save_as(path)
        print("DOWNLOAD", d.suggested_filename, os.path.getsize(path))
    except Exception as exc:
        print("export failed:", repr(exc)[:250])
        pg.screenshot(path=f"{OUT}/shots/daily-export-fail.png")
    b.close()
