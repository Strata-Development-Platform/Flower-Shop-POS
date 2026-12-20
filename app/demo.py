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


# Staff authorization still applies. Only local practice operations may mutate a public demo.
LIVE_WRITES = re.compile(
    r"/(?:demo/start|logout|checkout/|checkout/estimate|api/(?:"
    r"fsn/(?:acknowledge|inbox/[0-9]{1,24}/decision)|"
    r"staff/(?:display|order-columns|location|register)|web-orders/request/[0-9a-f]{32}|"
    r"orders(?:/quote|/bulk-status)?|order-drafts/[A-Za-z0-9_-]+(?:/delete)?|"
    r"order/\d+/(?:edit(?:/quote)?|ticket-printed|status|note|correct|void_item|draft|design-notes|link-customer)|"
    r"(?:quick-ticket|register)/(?:quote|checkout)|customer/\d+/profile|"
    r"fulfillment/\d+(?:/quote)?|collections/accounts/\d+(?:/quote)?))"
)


def live_allowed(method, path):
    if method in {"GET", "HEAD"}:
        return not path.startswith(("/api/admin/", "/api/operator/", "/api/terminal-print/", "/api/backup",
                                    "/api/settings/", "/api/phone-notifications", "/setup/", "/password/"))
    return method in {"POST", "PUT"} and bool(LIVE_WRITES.fullmatch(path))


def manager_id(db):
    if live_sample(db):
        row = db.execute("""SELECT id FROM staff_accounts WHERE username='sample-manager'
                            AND active=1 AND company_role IS NULL AND password_hash='disabled'""").fetchone()
        if row:
            return row[0]
    raise ValueError("Demo staff unavailable.")


def generation(db):
    return db.execute("SELECT v FROM meta WHERE k='live_demo_id'").fetchone()[0]


def theme_bar(choices, selected, default, query, generation_id):
    """Use installed designs only. Browser choices never update operator settings."""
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
