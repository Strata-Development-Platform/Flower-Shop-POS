"""Hidden hosting operator controls for the storefront."""
from contextlib import closing
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from html import escape
import json
import os
from pathlib import Path
import sqlite3

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jwt import InvalidTokenError
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import staff, storefront, storefront_themes, theme_operator, theme_upload
    from .request_payloads import bounded_body
else:
    import staff, storefront, storefront_themes, theme_operator, theme_upload
    from request_payloads import bounded_body

OPERATOR_DIGEST = "d5c9f502376c1396240b64117c5b5381cde2a4e93b3b651cfe4543c86d0482ee"
ROOT = theme_operator.ROOT
PRIVATE_HEADERS = theme_operator.HEADERS


def authenticate(username, password):
    if not isinstance(username, str) or not isinstance(password, str) or len(password) > 256:
        return False
    digest = pbkdf2_hmac("sha256", password.encode("utf-8"), b"strata-operator-v1", 600000).hex()
    return compare_digest(username.encode("utf-8"), b"strata-admin") and compare_digest(digest, OPERATOR_DIGEST)


def available_themes():
    directory = Path(os.environ.get("POS_STOREFRONT_THEME_DIR") or Path(__file__).resolve().parent.parent / "themes")
    themes = {"garden": "Garden", "atelier": "Atelier"}
    if directory.is_dir():
        for child in sorted(directory.iterdir()):
            if child.is_symlink() or not child.is_dir() or not storefront_themes.ID.fullmatch(child.name):
                continue
            if not os.environ.get("POS_STOREFRONT_THEME_DIR") and child.name not in storefront_themes.BUNDLED:
                continue
            try:
                themes[child.name] = storefront_themes.Theme(child.resolve(), child.name).label
            except (ValueError, OSError):
                continue
    return sorted(themes.items())


def manage(pos, action, hosting, design, *, actor=None):
    themes = dict(available_themes())
    with closing(pos.get_rw()) as db, db:
        if action == "save":
            if hosting not in ("0", "1") or design not in themes:
                raise ValueError("Choose an available design and hosting setting.")
            db.execute("BEGIN IMMEDIATE")
            if hosting == "0" or not storefront.hosting_available(db):
                storefront.set_activation(db, False)
            for key, value in (("operator_storefront_hosting", hosting), ("operator_storefront_design", design)):
                old = storefront.operator_setting(db, key, "")
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES (?,?)", (key, value))
                pos.audit(db, "storefront", "hosting", key, old, value, **({"actor": actor} if actor else {}))
        return storefront.hosting_available(db), storefront.design_key(db), themes


def page(hosting=None, design=None, themes=None, message=""):
    esc = lambda x: escape(str(x), quote=True)
    status = "<p>" + esc(message) + "</p>" if message else ""
    options = "".join('<option value="' + esc(k) + '"' + (" selected" if k == design else "") + ">" + esc(v) + "</option>" for k,v in (themes or {}).items())
    controls = ""
    if themes is not None:
        controls = ('<label>Hosting availability <select name="hosting"><option value="0"' + (" selected" if not hosting else "") + '>Off</option><option value="1"' + (" selected" if hosting else "") + '>Available</option></select></label>'
                    '<label>Assigned design <select name="design">' + options + '</select></label>'
                    '<p>Availability does not publish or enable the website. Use POS Website settings to save, preview, publish and enable it.</p>'
                    '<input type="hidden" name="action" value="save"><button type="submit">Save hosting settings</button>'
                    '<p>Enter operator credentials again to save.</p>')
    else:
        controls = '<input type="hidden" name="action" value="view"><button type="submit">Open management</button>'
    return HTMLResponse('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>Website hosting management</title></head><body><main><h1>Website hosting management</h1>' + status + '<form method="post" action="' + ROOT + '"><label>Operator username <input name="username" autocomplete="username" required></label><label>Operator password <input name="password" type="password" autocomplete="current-password" required></label>' + controls + '</form></main></body></html>', headers={"Cache-Control":"no-store", "X-Robots-Tag":"noindex, nofollow", "Content-Security-Policy":"default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"})


def install_package(pos, account, payload):
    with closing(pos.get_db()) as db:
        current = storefront.design_key(db)
    key, digest = theme_upload.install_zip(account, payload, current=current)
    with closing(pos.get_rw()) as db, db:
        pos.audit(db, "storefront", key, "theme_zip_sha256", None, digest, actor=theme_operator.USERNAME)
    return key


def execute_command(pos, account, action, body):
    installed = None
    if action == "install":
        installed = install_package(pos, account, body)
    if action == "save":
        selection = json.loads(body)
        if (not isinstance(selection, dict) or set(selection) != {"design", "hosting"}
                or not isinstance(selection["design"], str)):
            raise ValueError("Choose a design and hosting setting.")
        state = manage(pos, "save", selection["hosting"], selection["design"], actor=theme_operator.USERNAME)
    else:
        state = manage(pos, "view", None, None)
    hosting, design, themes = state
    return {"origin": account.origin, "hosting": hosting, "design": design,
            "themes": themes, "approved": sorted(account.approved), "installed": installed}


def install(pos):
    def denied():
        return JSONResponse({"error": "Access denied."}, 403, headers=PRIVATE_HEADERS)

    def unavailable():
        return JSONResponse({"error": "Check the shop's theme enrollment."}, 503, headers=PRIVATE_HEADERS)

    async def enrollment(request):
        if (not theme_operator.enabled() or pos.DEMO_MODE or getattr(pos, "LIVE_DEMO", False)
                or request.url.scheme != "https"):
            return None
        account = await run_in_threadpool(theme_operator.read_enrollment)
        if theme_operator.origin(str(request.base_url)) == account.origin:
            return account

    @pos.app.post(theme_operator.COMMAND, include_in_schema=False)
    async def operator_command(request: Request):
        # No browser cookies or staff passwords authorize this server-to-server endpoint.
        try:
            account = await enrollment(request)
            if not account:
                return denied()
            claims = theme_operator.verify_command(account, request.headers.get("authorization", ""))
        except (InvalidTokenError, ValueError, TypeError, RecursionError, OverflowError):
            return denied()
        except OSError:
            return unavailable()
        action = claims["action"]
        body = bytes(await bounded_body(request, theme_upload.MAX_ZIP if action == "install" else 2048))
        try:
            if not await run_in_threadpool(theme_operator.consume_command, account, claims, body):
                return denied()
            result = await run_in_threadpool(execute_command, pos, account, action, body)
        except (ValueError, RecursionError):
            return JSONResponse({"error": "Check the package or design selection."}, 400, headers=PRIVATE_HEADERS)
        except (OSError, sqlite3.Error):
            return unavailable()
        return JSONResponse(result, headers=PRIVATE_HEADERS)

    def allowed(request):
        user = staff.CURRENT.get()
        return not pos.DEMO_MODE and request.url.scheme == "https" and user and user.admin and not user.must_change_password

    @pos.app.get(ROOT, include_in_schema=False)
    async def website_operator_page(request: Request):
        if theme_operator.enabled():
            try:
                account = await enrollment(request)
            except (OSError, ValueError, RecursionError):
                return unavailable()
            if not account:
                return denied()
            target = account.issuer + ROOT + "/shops/" + storefront_themes._origin_host(account.origin)
            return RedirectResponse(target, 303, headers=PRIVATE_HEADERS)
        if not allowed(request):
            return JSONResponse({"error":"Access denied."}, 403)
        return page()

    @pos.app.post(ROOT, include_in_schema=False)
    async def website_operator_action(request: Request):
        if theme_operator.enabled():
            return denied()
        if not allowed(request):
            return JSONResponse({"error":"Access denied."}, 403)
        if not await run_in_threadpool(pos.reserve_auth_attempt, request.client.host if request.client else None):
            return page(message="Too many attempts. Try again later.")
        form = await pos.credential_form(request)
        if not await run_in_threadpool(authenticate, form.get("username"), form.get("password")):
            return page(message="Operator credentials were not accepted.")
        action = form.get("action")
        if action not in ("view", "save"):
            return page(message="Invalid request.")
        try:
            hosting, design, themes = await run_in_threadpool(manage, pos, action, form.get("hosting"), form.get("design"))
        except ValueError as exc:
            return page(message=str(exc))
        return page(hosting, design, themes, "Settings saved." if action == "save" else "")

