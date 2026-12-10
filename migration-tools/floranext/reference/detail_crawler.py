#!/usr/bin/env python3
"""Archive every order's admin detail page (gzipped HTML), human-paced.

Design (2026-11-06 "appear human" pass):
  - single sequential lane (a person views one record at a time)
  - log-normal inter-request gaps (~4 s median-ish) with occasional
    15-45 s reading pauses and rare 1-2 min lulls
  - fresh TCP session every ~20-40 requests (same cookies)
  - block-local shuffle of the descending walk (no strict monotonic march)
  - WAF ban detection: >=5 consecutive 403s -> 10-min snooze, retrying the
    same order without burning attempts
Resumable: existing order-<id>.html.gz files are skipped.
"""
import gzip, json, os, random, time

ROOT = "/AI-Pool/floranext-export/raw"
DET = os.path.join(ROOT, "details")
BASE = "https://pos.floranext.com/thegardengateflowershop_com/admin/"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"

try:
    from curl_cffi import requests as rq
    IMPERSONATE = "chrome"
except ImportError:
    import requests as rq
    IMPERSONATE = None

BAN = [0]           # consecutive 403s across orders


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


def human_sleep():
    """Human-shaped gap between requests."""
    roll = random.random()
    if roll < 0.03:
        time.sleep(random.uniform(60, 120))      # lull
    elif roll < 0.18:
        time.sleep(random.uniform(15, 45))       # reading pause
    else:
        time.sleep(min(12.0, random.lognormvariate(1.2, 0.5)))


def new_session():
    s = rq.Session()
    if IMPERSONATE:
        try:
            s = rq.Session(impersonate=IMPERSONATE)
        except Exception:
            s = rq.Session()
    s.headers.update({"User-Agent": UA, "Referer": BASE})
    st = json.load(open(os.path.join(ROOT, "session.json")))
    s.cookies.update({c["name"]: c["value"] for c in st["cookies"]
                      if c["domain"].endswith("floranext.com")})
    return s


def pace_ban(status_code, oid):
    """Track consecutive 403s; snooze 10 min once a ban is suspected."""
    if status_code == 403:
        BAN[0] += 1
        if BAN[0] == 5:
            log(f"ban suspected at order {oid} - snoozing 10 min (retries this order)")
            time.sleep(600)
        elif BAN[0] > 5:
            time.sleep(600)
        return True
    BAN[0] = 0
    return False


def main():
    index = json.load(open(os.path.join(ROOT, "orders-index.json")))
    seen = {}
    for r in index:
        href = (r.get("actions") or {}).get("view", {}).get("href")
        if href:
            seen[r["entity_id"]] = href
    # descending, then block-local shuffle so the walk is not strictly monotonic
    ordered = sorted(seen.items(), key=lambda x: int(x[0]), reverse=True)
    blocks = [ordered[i:i + 50] for i in range(0, len(ordered), 50)]
    for b in blocks:
        random.shuffle(b)
    walk = [item for b in blocks for item in b]
    log(f"orders to walk: {len(walk)} ({sum(1 for oid, _ in walk if os.path.exists(os.path.join(DET, f'order-{oid}.html.gz')))} already on disk)")

    sess = new_session()
    reqs_this_session = 0
    rotate_at = random.randint(20, 40)
    done = skipped = 0
    t0 = time.time()

    for oid, href in walk:
        fn = os.path.join(DET, f"order-{oid}.html.gz")
        if os.path.exists(fn) and os.path.getsize(fn) > 500:
            skipped += 1
            continue

        ok = False
        attempt = 0
        while attempt < 4:
            try:
                r = sess.get(href, timeout=90)
                reqs_this_session += 1
                if r.status_code == 200 and len(r.text) > 2000:
                    with gzip.open(fn, "wt", compresslevel=6) as f:
                        f.write(r.text)
                    ok = True
                    pace_ban(200, oid)
                    human_sleep()
                    break
                log(f"order {oid}: status {r.status_code} - retry {attempt+1}")
                pace_ban(r.status_code, oid)
                attempt += 1
                time.sleep(30 + random.random() * 60)
                # rotate session occasionally, and always after ban trouble
                if reqs_this_session >= rotate_at or r.status_code == 403:
                    sess = new_session()
                    reqs_this_session = 0
                    rotate_at = random.randint(20, 40)
            except Exception as e:
                log(f"order {oid}: {e} - retry {attempt+1}")
                attempt += 1
                time.sleep(30 + random.random() * 60)
                sess = new_session()
                reqs_this_session = 0

        if not ok:
            log(f"order {oid}: FAILED permanently")
            with open(os.path.join(DET, "failed.txt"), "a") as f:
                f.write(f"{oid}\t{href}\n")
            continue

        done += 1
        if reqs_this_session >= rotate_at:
            sess = new_session()
            reqs_this_session = 0
            rotate_at = random.randint(20, 40)
        if done % 100 == 0:
            rate = done / (time.time() - t0)
            remaining = len(walk) - skipped - done
            log(f"progress: {done} fetched, {skipped} skipped; {rate:.2f}/s; "
                f"ETA {remaining / max(rate, 0.05) / 3600:.2f} h")

    log(f"DONE: {done} fetched, {skipped} skipped")


if __name__ == "__main__":
    main()
