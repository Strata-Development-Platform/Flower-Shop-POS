"""Hidden hosting operator controls for the storefront."""
from contextlib import closing
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from html import escape
import os
from pathlib import Path
import sqlite3

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, StrictUndefined
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

if __package__:
    from . import staff, storefront, storefront_themes, theme_operator, theme_upload
    from .request_payloads import bounded_multipart
else:
    import staff, storefront, storefront_themes, theme_operator, theme_upload
    from request_payloads import bounded_multipart

OPERATOR_DIGEST = "d5c9f502376c1396240b64117c5b5381cde2a4e93b3b651cfe4543c86d0482ee"
ROOT = "/api/operator/website"
OPERATOR_PAGE = Environment(autoescape=True, undefined=StrictUndefined).from_string(
    (Path(__file__).parent / "templates" / "theme-operator.html").read_text(encoding="utf-8"))
PRIVATE_HEADERS = {
    "Cache-Control": "private, no-store", "Referrer-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
                               "base-uri 'none'; frame-ancestors 'none'",
}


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


def operator_page(account, dashboard=None, message="", status=200):
    return HTMLResponse(OPERATOR_PAGE.render(
        origin=account.origin, root=ROOT, message=message, dashboard=dashboard,
        approved=len(account.approved), username=theme_operator.USERNAME,
    ), status_code=status, headers=PRIVATE_HEADERS)


def install_package(pos, account, payload):
    with closing(pos.get_db()) as db:
        current = storefront.design_key(db)
    key, digest = theme_upload.install_zip(account, payload, current=current)
    with closing(pos.get_rw()) as db, db:
        pos.audit(db, "storefront", key, "theme_zip_sha256", None, digest, actor=theme_operator.USERNAME)
    return key


def install(pos):
    async def standard(request, *, upload=False):
        try:
            return await portal(request, upload=upload)
        except (sqlite3.Error, OSError, ValueError, RecursionError):
            return JSONResponse({"error": "Check the host's operator configuration."}, 503, headers=PRIVATE_HEADERS)

    async def portal(request, *, upload):
        denied = JSONResponse({"error": "Access denied."}, 403, headers=PRIVATE_HEADERS)
        if pos.DEMO_MODE or getattr(pos, "LIVE_DEMO", False) or request.url.scheme != "https":
            return denied
        account = await run_in_threadpool(theme_operator.read_account)
        if storefront_themes._origin_host(str(request.base_url)) != storefront_themes._origin_host(account.origin):
            return denied
        if request.method == "POST" and (
                request.headers.get("origin") != str(request.base_url).rstrip("/")
                or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"):
            return denied
        token = request.cookies.get(theme_operator.COOKIE)
        signed_in = await run_in_threadpool(theme_operator.valid_session, account, token)
        if request.method == "GET" and not signed_in:
            return operator_page(account)
        form = {}
        if request.method == "POST" and not upload:
            form = await pos.credential_form(request)
        action = form.get("action")
        if action == "login":
            client = request.client.host if request.client else "unknown"
            if not await run_in_threadpool(pos.reserve_auth_attempt, "theme-operator:" + client):
                return operator_page(account, message="Too many attempts. Try again later.", status=429)
            if not await run_in_threadpool(account.accepts, form.get("username"), form.get("password")):
                return operator_page(account, message="Operator credentials were not accepted.", status=401)
            session = await run_in_threadpool(theme_operator.start_session, account, token)
            response = RedirectResponse(ROOT, 303, headers=PRIVATE_HEADERS)
            response.set_cookie(theme_operator.COOKIE, session, secure=True, httponly=True,
                                samesite="strict", max_age=theme_operator.LIFETIME)
            return response
        if not signed_in or (request.method == "POST" and not upload and (
                account != await run_in_threadpool(theme_operator.read_account)
                or not await run_in_threadpool(theme_operator.valid_session, account, token))):
            return denied
        if action == "logout":
            await run_in_threadpool(theme_operator.end_session, account, token)
            response = RedirectResponse(ROOT, 303, headers=PRIVATE_HEADERS)
            response.delete_cookie(theme_operator.COOKIE, secure=True, httponly=True, samesite="strict")
            return response
        message, status = "", 200
        try:
            if upload:
                async with bounded_multipart(request, theme_upload.MAX_ZIP + 65536, max_files=1) as fields:
                    file = fields.get("package")
                    if not isinstance(file, UploadFile):
                        raise ValueError("Choose a theme ZIP to install.")
                    payload = await file.read(theme_upload.MAX_ZIP + 1)
                if (not await run_in_threadpool(theme_operator.valid_session, account, token)
                        or account != await run_in_threadpool(theme_operator.read_account)):
                    return denied
                key = await run_in_threadpool(install_package, pos, account, payload)
                message = f"Installed {key}. Select it below to assign it. The current design is unchanged."
            elif request.method == "POST":
                if action != "save":
                    return denied
                await run_in_threadpool(manage, pos, "save", form.get("hosting"), form.get("design"),
                                        actor=theme_operator.USERNAME)
                message = "Hosting settings saved."
        except ValueError as exc:
            message, status = str(exc), 400
        except OSError:
            message, status = "Check the private package and theme directory permissions.", 500
        dashboard = await run_in_threadpool(manage, pos, "view", None, None)
        return operator_page(account, dashboard, message, status)

    @pos.app.post(ROOT + "/themes", include_in_schema=False)
    async def install_theme(request: Request):
        if not theme_operator.enabled():
            return JSONResponse({"error": "Access denied."}, 403, headers=PRIVATE_HEADERS)
        return await standard(request, upload=True)

    def allowed(request):
        user = staff.CURRENT.get()
        return not pos.DEMO_MODE and request.url.scheme == "https" and user and user.admin and not user.must_change_password

    @pos.app.get(ROOT, include_in_schema=False)
    async def website_operator_page(request: Request):
        if theme_operator.enabled():
            return await standard(request)
        if not allowed(request):
            return JSONResponse({"error":"Access denied."}, 403)
        return page()

    @pos.app.post(ROOT, include_in_schema=False)
    async def website_operator_action(request: Request):
        if theme_operator.enabled():
            return await standard(request)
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

