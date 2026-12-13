"""Read-only public access to databases generated specifically for the demo."""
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
