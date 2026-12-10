#!/usr/bin/env python3
"""Export every Generatereport as CSV via its exportCsv endpoint."""
import json, re, requests, time

ROOT = "/AI-Pool/floranext-export/raw"
REPORTS = {  # name -> page key (from admin menu)
 "report-daily-sales": "1d41413a7b275b5855493272bcc9381429b770451a1c70a332f9c7f34562e5c1",
 "report-sales-tax": "f333364cf24916d387289f21740f13b7ced0c29a851242860b63f247c50a0658",
 "report-sales-summary": "0a3c0b4012cf982a96da2075c9d920b83be633c9d0a16a8db563d3cf887db278",
 "report-sales-by-product": "208c80580ddd9000ef63b96f542f546e8c26b8074ab6f66f8d24c7d2b770799d",
 "report-product-category": "2d073df48695ece9acb2173614f5b58900b8f310f51fd78dada7bc3372002165",
 "report-employee": "df0f0f8c7821f66f14befd60796a0251e7b5d42320abd7f7153d734bce9333e4",
 "report-wire-service": "8cc6dcaa437e1ddde1c262365d4b3de4268bf3005cf2e65cc626d2caddcf1039",
 "report-houseaccount-activity": "9b5e755c9f26ee344cbe9ba14c99a7a285901796778d3f8f65a685284641abe0",
 "report-mileage": "46e61ae798c6bd2112546a0b39096c759c6b02c370d246b1db04f0e8ee7e8f52",
}

def log(m): print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)

def main():
    s = json.load(open(f"{ROOT}/session.json"))
    cookies = {c["name"]: c["value"] for c in s["cookies"] if c["domain"].endswith("floranext.com")}
    UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
    B = "https://pos.floranext.com/thegardengateflowershop_com/admin/"
    sess = requests.Session(); sess.cookies.update(cookies)
    sess.headers.update({"User-Agent": UA, "Referer": B})
    h = sess.get(B, timeout=30).text
    fk = re.search(r"FORM_KEY = '([A-Za-z0-9]+)'", h).group(1)
    for name, key in REPORTS.items():
        try:
            page = sess.get(B + f"generatereport/reports/{name.replace('report-','')}/" if False else B, timeout=30)
        except Exception:
            pass
        # build page URL: menu keys were captured with full paths
    # simpler: hardcode page paths captured earlier
    pages = {
     "report-daily-sales": "generatereport/reports/daily/index/key/1d41413a7b275b5855493272bcc9381429b770451a1c70a332f9c7f34562e5c1/",
     "report-sales-tax": "generatereport/reports/sales_tax/index/key/f333364cf24916d387289f21740f13b7ced0c29a851242860b63f247c50a0658/",
     "report-sales-summary": "generatereport/reports/sales/summary/key/0a3c0b4012cf982a96da2075c9d920b83be633c9d0a16a8db563d3cf887db278/",
     "report-sales-by-product": "generatereport/reports/report_product/item/key/208c80580ddd9000ef63b96f542f546e8c26b8074ab6f66f8d24c7d2b770799d/",
     "report-product-category": "generatereport/reports/report_product/category/key/2d073df48695ece9acb2173614f5b58900b8f310f51fd78dada7bc3372002165/",
     "report-employee": "generatereport/osposreport/employee/index/key/df0f0f8c7821f66f14befd60796a0251e7b5d42320abd7f7153d734bce9333e4/",
     "report-wire-service": "generatereport/wireoutreport/report/index/key/8cc6dcaa437e1ddde1c262365d4b3de4268bf3005cf2e65cc626d2caddcf1039/",
     "report-houseaccount-activity": "generatereport/houseaccount/activity/report/key/9b5e755c9f26ee344cbe9ba14c99a7a285901796778d3f8f65a685284641abe0/",
     "report-mileage": "generatereport/mileage/report/index/key/46e61ae798c6bd2112546a0b39096c759c6b02c370d246b1db04f0e8ee7e8f52/",
    }
    for name, path in pages.items():
        try:
            page = sess.get(B + path, timeout=60)
            ph = page.text
            mu = re.search(r'"export_url":"([^"]+)"', ph)
            if not mu:
                log(f"{name}: no export_url found"); continue
            ex = mu.group(1).replace("\\/", "/")
            if not ex.startswith("http"): ex = B + ex
            # locate default data blob to derive filter field names
            md = re.search(r'"data":(\{.+?\})\}\},', ph)
            fields = {"form_key": fk}
            if md:
                try:
                    blob = json.loads(md.group(1))
                    def flat(prefix, obj):
                        for k, v in obj.items():
                            if isinstance(v, dict): flat(f"{prefix}[{k}]", v)
                            else: fields[prefix + f"[{k}]"] = v
                    flat("", blob)
                except Exception as e:
                    log(f"{name}: data blob parse: {e}")
            r = sess.post(ex, data=fields, timeout=300)
            ct = r.headers.get("content-type", "")
            ok = r.status_code == 200 and "html" not in ct and len(r.text) > 50
            if ok:
                open(f"{ROOT}/{name}.csv", "wb").write(r.content)
                log(f"{name}: OK {len(r.content)} bytes, {r.text.count(chr(10))} lines")
            else:
                log(f"{name}: FAIL {r.status_code} {ct} {r.text[:120]}")
            time.sleep(2)
        except Exception as e:
            log(f"{name}: EXC {e}")

if __name__ == "__main__":
    main()
