"""Public access policies for the read-only walkthrough and disposable demo shop."""
import re

VISITOR = "demo-visitor"
SESSION_TTL = 30 * 60

READ_PATHS = re.compile(
    r"/(?:|pos/?|login|favicon\.ico|api/(?:staff/session|settings|orders|filters|search|catalog|categories|"
    r"catalog/by-category|order/-?\d+(?:/prints|/audit|/delivery-proof/(?:photo|signature))?|customers|customer/-?\d+|customer-account|"
    r"deliveries(?:/summary)?|delivery-history(?:/proof/(?:order|paper)/-?\d+/(?:photo|signature))?|dispatch/(?:drivers|routes)|production|collections|reports/[a-z-]+|"
    r"proposals|proposal/-?\d+(?:/sections|/payments)?|standing-orders(?:/due)?)|"
    r"print/(?:-?\d+/(?:invoice|workorder|ticket|receipt)|accounts/[^/]+/receivables|"
    r"proposal/-?\d+/(?:contract|workorder|worksheet)))"
)


def marked(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
                and db.execute("SELECT 1 FROM meta WHERE k='demo' AND v='1'").fetchone())


def prepare(db):
    db.execute("INSERT OR IGNORE INTO staff_accounts(username,name,password_hash) VALUES (?,?,'disabled')",
               (VISITOR, "Demo visitor"))
    visitor = db.execute("SELECT id FROM staff_accounts WHERE username=?", (VISITOR,)).fetchone()[0]
    db.executemany("INSERT OR IGNORE INTO staff_locations(staff_id,location_id,grant_name) VALUES (?,1,?)",
                   [(visitor, grant) for grant in ("orders", "events", "account_history", "dispatch", "production", "reports", "standing")])


def allowed(method, path):
    if method == "POST":
        return path in {"/demo/start", "/logout"}
    return method in {"GET", "HEAD"} and (path.startswith("/static/") or bool(READ_PATHS.fullmatch(path)))


def visitor_id(db):
    return db.execute("SELECT id FROM staff_accounts WHERE username=? AND active=1 AND company_role IS NULL",
                      (VISITOR,)).fetchone()[0]


def live_sample(db):
    """Live-style access requires a separately provisioned, disposable demo."""
    return marked(db) and db.execute(
        "SELECT count(*) FROM meta WHERE k IN ('sample','live_demo') AND v='1'").fetchone()[0] == 2


# Public examples, provisioned only inside a new live-demo database. Standalone
# app users never have a POS password or an entry in the POS role selector.
POS_USERS = {"admin": (101, "demo-admin", "Garden101", "owner"),
             "staff": (102, "demo-staff", "Petal102", None)}
CLOCK_USER = (106, "demo-clock", "Bloom106")
DRIVER_CODES = {101: "7101", 102: "7102", 104: "7104"}
STANDALONE = {"driver": "/delivery-log", "clock": "/timeclock"}
RESERVED_IDS = set(DRIVER_CODES) | {CLOCK_USER[0]}


def seed_roles(db):
    if not live_sample(db):
        raise ValueError("Demo roles require a disposable shop.")
    if __package__:
        from . import staff
    else:
        import staff

    for uid, username, password, company in POS_USERS.values():
        hashed = staff.PASSWORDS.hash(password)
        db.execute("UPDATE staff_accounts SET username=?,password_hash=?,company_role=? WHERE id=?",
                   (username, hashed, company, uid))
        db.execute("INSERT INTO time_app_credentials VALUES (?,?)", (uid, hashed))
    db.execute("UPDATE staff_accounts SET username='demo-driver' WHERE id=104")
    uid, username, password = CLOCK_USER
    db.execute("UPDATE staff_accounts SET username=? WHERE id=?", (username, uid))
    db.execute("INSERT INTO time_app_credentials VALUES (?,?)", (uid, staff.PASSWORDS.hash(password)))
    db.executemany("INSERT INTO staff_locations VALUES (?,1,?)", [
        (101, "driver"), (101, "time_self"), (102, "driver"), (102, "dispatcher"),
        (102, "designer"), (102, "collect"), (102, "account_history"), (102, "events"),
    ])
    db.execute("INSERT INTO time_profiles VALUES (101,1,'employee','hourly',1)")
    db.execute("INSERT INTO time_profile_terms VALUES (101,0,'employee','hourly',1)")
    db.execute("INSERT INTO time_jobs(worker,name,active) VALUES (101,'Shop management',1)")
    db.execute("""INSERT INTO time_rates(worker,job,unit,amount,currency,starts)
                  SELECT 101,'Shop management',unit,'26.00',currency,starts FROM time_rates WHERE worker=102""")
    # The sample schedule starts today. Give the preceding week a complete
    # payable example without involving a processor or changing regular shops.
    db.execute("""INSERT INTO time_cards(worker,location,schedule,relationship,basis,zone,
        jurisdiction,job,started,ended) SELECT 101,location,schedule,relationship,basis,zone,
        jurisdiction,'Shop management',started,ended FROM time_cards WHERE worker=102""")
    db.execute("INSERT INTO payroll_settings VALUES (1,'sample','provider',0)")
    db.executemany("INSERT INTO payroll_workers VALUES (?,?,0)", [(101, "SAMPLE-101"), (102, "SAMPLE-102")])


def pos_id(db, role):
    if role in POS_USERS and live_sample(db):
        uid, username, _, company = POS_USERS[role]
        if db.execute("""SELECT 1 FROM staff_accounts WHERE id=? AND username=? AND active=1
                         AND company_role IS ? AND must_change_password=0""", (uid, username, company)).fetchone():
            return uid
    raise ValueError("Demo staff unavailable.")


def login_page(template, destination):
    from urllib.parse import quote
    page = template.replace("%%NEXT%%", quote(destination, safe=""))
    for role, (uid, username, password, _) in POS_USERS.items():
        page = page.replace(f"%%{role}_user%%", username).replace(f"%%{role}_password%%", password)
        page = page.replace(f"%%{role}_code%%", DRIVER_CODES[uid])
    return (page.replace("%%clock_user%%", CLOCK_USER[1]).replace("%%clock_password%%", CLOCK_USER[2])
            .replace("%%driver_code%%", DRIVER_CODES[104]))


def driver_page(page, user_id=None):
    code = DRIVER_CODES.get(user_id, DRIVER_CODES[104])
    return (page.replace("<body>", '<body data-live-demo>')
            .replace("<main>", '<main><p><a href="/login?switch=1">Switch demo role</a> · Sample deliveries only. Do not visit these addresses.</p>')
            .replace('id="code"', f'id="code" value="{code}"')
            .replace('Your delivery code (4–32 letters or numbers)', f'Demo driver access code · {code}')
            .replace("While this app is open, your location is shared with the shop if you allow location access. You can stop sharing in the app.",
                     "Try a delivery with a sample photo, GPS location and signature.")
            .replace('<section class="panel location">', '<section class="panel location" hidden>')
            .replace('id="log-paper"', 'id="log-paper" hidden'))


def clock_page(page, user_id=None):
    _, username, password = next((u[:3] for u in POS_USERS.values() if u[0] == user_id), CLOCK_USER)
    return (page.replace("<main>", '<main><p><a href="/login?switch=1">Switch demo role</a> · Sample shift</p>')
            .replace('id="username"', f'id="username" value="{username}"')
            .replace('id="password"', f'id="password" value="{password}"')
            .replace("Use your POS password unless you have a separate Timeclock password.",
                     f"Demo username {username} · Password {password}"))


# The normal staff guard and per-location checks still apply on each route.
# Never expose operator controls, real integrations, printing jobs or restores.
LIVE_WRITES = re.compile(
    r"/(?:demo/start|login|logout|checkout/|checkout/estimate|"
    r"delivery-log/api/(?:session|logout|routes|stops/\d+/delivered)|timeclock/api/(?:verify|punch|cancel|week)|api/(?:"
    r"fsn/(?:acknowledge|inbox/[0-9]{1,24}/decision)|"
    r"staff/(?:display|order-columns|location|register)|web-orders/request/[0-9a-f]{32}|"
    r"orders(?:/quote|/bulk-status|/\d+/split-quote)?|order-drafts/[A-Za-z0-9_-]+(?:/delete)?|"
    r"order/\d+/(?:edit(?:/quote)?|ticket-printed|status|note|correct|void_item|draft|design-notes|link-customer|payment-type)|"
    r"(?:quick-ticket|register)/(?:quote|checkout)|customer/\d+/(?:profile|link-profile)|"
    r"fulfillment/\d+(?:/quote|/transfer)?|collections/accounts/\d+(?:/quote)?|"
    r"timeclock/(?:verify|punch|cancel|week|transfer|manual|request|review|approve|schedule_preview|schedule|"
    r"employee|remove_employee|profile|rate|job|branch|break_policy|period|close|reopen)|payroll|location/settings|"
    r"settings(?:/(?:payment-types|order-designers|address-shortcuts|terminal-printers)(?:/[\w-]+)?)?|"
    r"admin/(?:staff|locations|registers|storefront|delivery-log/codes/\d+|delivery-history/(?:order|paper)/\d+)|"
    r"catalog(?:/delete|/status|/products/\d+)?|dispatch/(?:routes|\d+/(?:driver|instructions))|"
    r"standing-orders(?:/\d+(?:/delete|/generate)?)?|proposals|proposal-(?:components|templates)|"
    r"proposal/\d+(?:/items(?:/\d+(?:/delete)?)?|/sections|/pricing)?|"
    r"accounting/late-fees/(?:assess|policy|remove)|collections/\d+(?:/adjustments)?|"
    r"gift-cards(?:/\d+/redeem)?|vendor-billing/(?:invoices|vendors)(?:/\d+(?:/void)?)?))"
)


def live_allowed(method, path):
    if method in {"GET", "HEAD"}:
        return not path.startswith(("/api/operator/", "/api/terminal-print/", "/api/backup", "/api/admin/backup",
                                    "/api/phone-notifications", "/setup/", "/password/"))
    return method in {"POST", "PUT", "DELETE"} and bool(LIVE_WRITES.fullmatch(path))


def generation(db):
    return db.execute("SELECT v FROM meta WHERE k='live_demo_id'").fetchone()[0]


def theme_bar(choices, selected, default, query, generation_id):
    """Use the demo rotation only. Browser choices never update operator settings."""
    from html import escape
    from urllib.parse import parse_qsl, urlencode

    themes = dict(choices)
    keys = list(themes)
    design = selected if selected in themes else default if default in themes else keys[0]
    index = keys.index(design)
    params = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != "theme"]

    def arrow(step, label, symbol):
        target = keys[(index + step) % len(keys)]
        href = "?" + urlencode([*params, ("theme", target)])
        return (f'<a class="demo-arrow" href="{escape(href)}" aria-label="{label} theme" '
                f'title="{label} theme">{symbol}</a>')

    return design, (
        f'<div class="shop-demo" data-demo-generation="{escape(generation_id)}"><span>Flower Shop POS demo · Resets hourly</span>'
        '<nav aria-label="Storefront theme">' + arrow(-1, "Previous", "‹") +
        f'<strong><small>Theme {index + 1} of {len(keys)}</small>{escape(themes[design])}</strong>' +
        arrow(1, "Next", "›") + '</nav><a href="/pos">View POS</a></div>')
