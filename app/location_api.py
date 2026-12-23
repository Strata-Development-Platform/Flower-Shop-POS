"""Location administration and operations that have their own permission boundaries."""
from contextlib import closing
from decimal import Decimal
from hashlib import sha256
import json
import re
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import card_display, fsn_orders, local_time, order_refunds, gateway_checkout
    from .request_payloads import STANDARD_JSON_LIMIT, json_object
    from . import customer_accounts, delivery_routing, financials, order_pricing, payment_types, print_contacts, receipt_printing, receivables, staff
else:
    import fsn_orders, local_time
    from request_payloads import STANDARD_JSON_LIMIT, json_object
    import card_display, order_refunds, gateway_checkout
    import customer_accounts, delivery_routing, financials, order_pricing, payment_types, print_contacts, receipt_printing, receivables, staff


def error(message, status=400):
    return JSONResponse({"error": message}, status)


def install(pos):
    app = pos.app

    def audit(con, table, row, field, old, new):
        pos.audit(con, table, row, field, old, new)

    def user():
        return staff.CURRENT.get()

    async def data(request):
        return await json_object(request, STANDARD_JSON_LIMIT)

    @app.get("/api/staff/session")
    async def staff_session_info(request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(session_info, user())

    def session_info(u):
        with closing(pos.get_db()) as con:
            locations = [{**loc, "can_transfer": u.allows("approvals", loc["id"]), "time_zone": staff.location_time_zone(con, loc["id"])}
                         for loc in staff.available_locations(con, u.id, u.company_role)]
            time_zone = staff.location_time_zone(con, u.location)
            display = staff.display_preferences(con, u.id)
            alerts = pos.order_notifications.client_options(pos, con)
            email = con.execute("SELECT email FROM staff_accounts WHERE id=?", (u.id,)).fetchone()[0]
            registers = [dict(row) for row in con.execute("SELECT id,name FROM registers WHERE location_id=? AND active=1 ORDER BY id", (u.location,))]
        permissions = sorted(permission for permission in set().union(*staff.ROLE_PERMISSIONS.values(), staff.EXTRA_PERMISSIONS)
                             if u.allows(permission) or permission in staff.PAYROLL_PERMISSIONS
                             and any(permission in grants for grants in u.grants.values()))
        return {"staff_id": u.id, "name": u.name, "email": email,
                "admin": u.admin, "owner": u.company_role == "owner", "location": u.location,
                "locations": locations, "register": u.register, "registers": registers, "permissions": permissions, "company_reports": u.admin or u.company_role == "bookkeeper",
                "display": display, "time_zone": time_zone, **alerts}

    @app.post("/api/staff/display")
    async def save_display_preferences(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        text_size, bold = body.get("text_size"), body.get("bold")
        if (body.keys() != staff.DEFAULT_DISPLAY.keys() or type(text_size) is not int
                or text_size not in staff.DISPLAY_SIZES or type(bold) is not bool):
            return error("Choose a supported text size and bold setting.")
        with closing(pos.get_rw()) as con, con:
            con.execute("""INSERT INTO staff_display_preferences (staff_id,text_size,bold) VALUES (?,?,?)
                ON CONFLICT(staff_id) DO UPDATE SET text_size=excluded.text_size,bold=excluded.bold""",
                        (user().id, text_size, bold))
        return {"display": body}

    @app.get("/api/staff/order-columns")
    async def order_columns_get(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            return staff.order_columns_view(con, user().id)

    @app.post("/api/staff/order-columns")
    async def order_columns_save(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        if body == {"reset": True} and type(body["reset"]) is bool:
            selected = None
        elif body.keys() == {"columns"}:
            try:
                selected = staff.normalize_order_columns(body["columns"])
            except ValueError as exc:
                return error(str(exc))
        else:
            return error("Choose columns or reset to the default layout.")
        with closing(pos.get_rw()) as con, con:
            if selected is None:
                con.execute("UPDATE staff_display_preferences SET order_columns=NULL WHERE staff_id=?", (user().id,))
            else:
                con.execute("""INSERT INTO staff_display_preferences(staff_id,text_size,bold,order_columns) VALUES(?,?,?,?)
                    ON CONFLICT(staff_id) DO UPDATE SET order_columns=excluded.order_columns""",
                    (user().id, staff.DEFAULT_DISPLAY["text_size"], staff.DEFAULT_DISPLAY["bold"], json.dumps(selected)))
            return staff.order_columns_view(con, user().id)

    @app.post("/api/staff/location")
    async def switch_location(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        location = body.get("location_id")
        u = user()
        if location is None:
            if not (u.admin or u.company_role == "bookkeeper"):
                return error("Select an assigned location.", 403)
        elif type(location) is not int or location not in u.grants:
            return error("Select an assigned location.", 403)
        with closing(pos.get_rw()) as con, con:
            con.execute("UPDATE staff_sessions SET location_id=?,register_id=? WHERE digest=?",
                        (location, staff.default_register(con, location), staff.digest(request.cookies[pos.COOKIE])))
        return {"ok": True}

    @app.post("/api/staff/register")
    async def switch_register(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        register = body.get("register_id")
        with closing(pos.get_rw()) as con, con:
            if type(register) is not int or not con.execute(
                    "SELECT 1 FROM registers WHERE id=? AND location_id=? AND active=1", (register, user().location)).fetchone():
                return error("Select a register at your location.", 403)
            con.execute("UPDATE staff_sessions SET register_id=? WHERE digest=?",
                        (register, staff.digest(request.cookies[pos.COOKIE])))
        return {"ok": True}

    @app.post("/api/staff/password")
    async def change_staff_password(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            token = await run_in_threadpool(pos.update_staff_password, user(),
                                            body.get("current_password"), body.get("password") or "")
        except ValueError as exc:
            return error(str(exc))
        return pos.set_session_cookie(JSONResponse({"ok": True}), request, token)

    @app.post("/api/staff/login-email")
    async def change_staff_login_email(request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        if "email" not in body:
            return error("Enter a login email or clear the field to remove it.")
        try:
            email = staff.validate_login_email(body["email"])
        except ValueError as exc:
            return error(str(exc))
        if not await run_in_threadpool(pos.reserve_auth_attempt, request.client.host if request.client else None):
            return error("Too many attempts. Try again later.", 429)
        actor = user()
        account = await run_in_threadpool(pos.verify_staff_credentials, actor.username, body.get("current_password"))
        if not account or account["id"] != actor.id or account["must_change_password"]:
            return error("Current password is incorrect.", 401)
        with closing(pos.get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            current = staff.login_account(con, actor.username)
            if (not current or current["id"] != actor.id or current["must_change_password"]
                    or current["password_hash"] != account["password_hash"]):
                return error("Your sign-in details changed. Try again.", 409)
            if email and staff.login_identifier_taken(con, email, actor.id):
                return error("That email address is already used to sign in.", 409)
            if con.execute("UPDATE staff_accounts SET email=? WHERE id=? AND email IS NOT ?",
                           (email, actor.id, email)).rowcount:
                audit(con, "staff_accounts", actor.id, "login_email_changed", None, True)
        return {"email": email}

    @app.get("/api/admin/staff")
    async def list_staff(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            rows = [dict(row) for row in con.execute("SELECT id,username,name,email,active,company_role,must_change_password FROM staff_accounts ORDER BY name")]
            for row in rows:
                row["grants"] = [dict(grant) for grant in con.execute(
                    "SELECT location_id,grant_name FROM staff_locations WHERE staff_id=? ORDER BY location_id,grant_name", (row["id"],))]
            locations = [dict(row) for row in con.execute("SELECT id,code,name,active FROM locations ORDER BY id")]
        return {"rows": rows, "locations": locations, "roles": list(staff.ROLE_PERMISSIONS),
                "extra_permissions": sorted(staff.EXTRA_PERMISSIONS)}

    @app.post("/api/admin/staff")
    async def save_staff(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            target = body.get("id")
            if target is not None and type(target) is not int:
                raise ValueError("Choose a staff account.")
            if getattr(pos, "LIVE_DEMO", False) and target in pos.demo.RESERVED_IDS:
                return error("The public demo logins are reserved. Create a practice user instead.", 403)
            company = body.get("company_role")
            if company not in (None, "admin", "bookkeeper"):
                raise ValueError("Choose a supported company role.")
            active = body.get("active", True)
            if type(active) is not bool:
                raise ValueError("Choose whether the account is active.")
            grants = body.get("grants", [])
            if not isinstance(grants, list) or len(grants) > 500:
                raise ValueError("Choose staff roles and locations.")
            validated = set()
            for grant in grants:
                if (not isinstance(grant, dict) or type(grant.get("location_id")) is not int
                        or not isinstance(grant.get("grant_name"), str)
                        or grant["grant_name"] not in staff.ROLE_PERMISSIONS.keys() | staff.EXTRA_PERMISSIONS):
                    raise ValueError("Choose a valid location and role.")
                validated.add((grant["location_id"], grant["grant_name"]))
            roles = {role for _, role in validated}
            if "timeclock_only" in roles and (roles != {"timeclock_only"} or company):
                raise ValueError("Timeclock Only cannot be combined with POS or company roles.")
            if active and not (validated or company):
                raise ValueError("Assign a location role or a company role.")
            password = body.get("password") or None
            # Older forms sent a hidden, checked box even on unrelated profile edits.
            # Only an explicit current-password edit can change the flag without a reset.
            require_change = (body.get("must_change_password", False) if password is not None
                              else body.get("current_password_requires_change"))
            if type(require_change) is not bool and (password is not None or require_change is not None):
                raise ValueError("Choose whether to require a password change at next sign-in.")
            if not target and password is None:
                raise ValueError("Enter an initial password.")
            username, name = staff.validate_identity(body.get("username"), body.get("name"), password)
            email = staff.validate_login_email(body.get("email"))
            encoded = await run_in_threadpool(staff.PASSWORDS.hash, password) if password is not None else None
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                existing = con.execute("SELECT * FROM staff_accounts WHERE id=?", (target,)).fetchone()
                if target is not None and existing is None:
                    return error("Staff account not found.", 404)
                if (existing and existing["company_role"] == "owner") or target == user().id:
                    return error("Use your personal account settings to change your password.", 403)
                if (company == "admin" or existing and existing["company_role"] == "admin") and user().company_role != "owner":
                    return error("Only the owner can manage administrator accounts.", 403)
                if user().company_role != "owner":
                    old_payroll = {(row[0], row[1]) for row in con.execute(
                        "SELECT location_id,grant_name FROM staff_locations WHERE staff_id=?", (target,))
                        if row[1] in staff.PAYROLL_PERMISSIONS}
                    if old_payroll != {grant for grant in validated if grant[1] in staff.PAYROLL_PERMISSIONS}:
                        return error("Only the owner can change payroll access.", 403)
                available = {row[0] for row in con.execute("SELECT id FROM locations WHERE active=1")}
                if any(location not in available for location, _ in validated):
                    raise ValueError("Choose an active location.")
                if existing and "email" not in body:
                    email = existing["email"]
                if staff.login_identifier_taken(con, username, target):
                    return error("That username is already in use.", 409)
                if email and staff.login_identifier_taken(con, email, target):
                    return error("That email address is already used to sign in.", 409)
                requirement_changed = (require_change is not None and
                                       (not existing or existing["must_change_password"] != require_change))
                if target:
                    con.execute("""UPDATE staff_accounts SET username=?,name=?,email=?,active=?,company_role=?,
                        password_hash=coalesce(?,password_hash),
                        must_change_password=coalesce(?,must_change_password)
                        WHERE id=?""", (username, name, email, active, company, encoded,
                                        require_change, target))
                    if encoded or requirement_changed or not active:
                        con.execute("DELETE FROM staff_sessions WHERE staff_id=?", (target,))
                else:
                    target = con.execute("""INSERT INTO staff_accounts(username,name,email,active,company_role,password_hash,must_change_password)
                                         VALUES(?,?,?,?,?,?,?)""",
                                         (username, name, email, active, company, encoded, require_change)).lastrowid
                if encoded or requirement_changed:
                    audit(con, "staff_accounts", target, "must_change_password",
                          existing["must_change_password"] if existing else None, int(require_change))
                if email != (existing["email"] if existing else None):
                    audit(con, "staff_accounts", target, "login_email_changed", None, True)
                con.execute("DELETE FROM staff_locations WHERE staff_id=?", (target,))
                con.executemany("INSERT INTO staff_locations VALUES(?,?,?)",
                                [(target, location, role) for location, role in sorted(validated)])
                audit(con, "staff_accounts", target, "access", None,
                      json.dumps({"active": active, "company_role": company, "grants": sorted(validated)}))
        except sqlite3.IntegrityError:
            return error("That username is already in use.", 409)
        except ValueError as exc:
            return error(str(exc))
        return {"ok": True, "id": target}

    contact_keys = ("shop_addr1", "shop_addr2", "shop_phone", "shop_email", "shop_website", "hours")

    def directory_entry(con, row, defaults):
        custom = staff.location_settings(con, row["id"])
        base = defaults.copy()
        if row["id"] != 1:
            base.update(shop_addr1="", shop_addr2="", shop_phone="")
        return dict(row, defaults=base, storefront_selectable=custom.get("storefront_selectable", True), contacts={k: custom[k] for k in contact_keys if k in custom})

    @app.get("/api/admin/locations")
    async def store_directory(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            settings = pos.read_settings(con)
            defaults = {k: settings.get(k, "") for k in contact_keys}
            rows = [directory_entry(con, row, defaults) for row in con.execute(
                "SELECT id,code,name,active FROM locations ORDER BY active DESC,name COLLATE NOCASE")]
        return {"rows": rows, "defaults": dict(defaults, shop_addr1="", shop_addr2="", shop_phone="")}

    def save_contacts(con, target, changes):
        if not isinstance(changes, dict) or changes.keys() - set(contact_keys):
            raise ValueError("Choose valid store contact fields.")
        settings = staff.location_settings(con, target)
        for key, value in changes.items():
            before = settings.get(key)
            if value is None:
                settings.pop(key, None)
            else:
                if not isinstance(value, str) or len(value) > 500:
                    raise ValueError("Store contact fields accept up to 500 characters each.")
                value = value.strip()
                if key != "hours" and re.search(r"[\x00-\x1f\x7f]", value):
                    raise ValueError("Use one line per contact field.")
                if key == "shop_email" and value and not re.fullmatch(r"[^@\s]+@[^@\s]+", value):
                    raise ValueError("Enter a valid store email address.")
                if key == "shop_website" and value and not re.fullmatch(
                        r"(?:https?://)?[a-z0-9.-]+(?::[0-9]+)?(?:[/?#][^\s]*)?", value, re.I):
                    raise ValueError("Enter a website such as example.com or https://example.com.")
                settings[key] = value
            if before != settings.get(key):
                audit(con, "locations", target, key, before, settings.get(key))
        con.execute("UPDATE locations SET settings=? WHERE id=?", (json.dumps(settings), target))
        if changes.keys() & {"shop_addr1", "shop_addr2"}:
            effective = pos.read_settings(con, location=target)
            if delivery_routing.enabled(effective):
                delivery_routing.shop_address(effective)

    @app.post("/api/admin/locations")
    async def save_location(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            code, name = body.get("code"), body.get("name")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,12}", code):
                raise ValueError("Enter a unique code of up to 12 letters, digits or hyphens.")
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
                raise ValueError("Enter a location name of up to 100 characters.")
            target, active = body.get("id"), body.get("active", True)
            if (target is not None and type(target) is not int) or type(active) is not bool:
                raise ValueError("Choose a location and its active status.")
            if target == 1 and not active:
                raise ValueError("The original shop must stay active.")
            if getattr(pos, "LIVE_DEMO", False) and (
                    target == 2 and not active or target == 1 and body.get("storefront_selectable") is False):
                raise ValueError("Keep the sample storefront and Timeclock locations available.")
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                if target is None:
                    target = con.execute("INSERT INTO locations(code,name,active) VALUES(?,?,?)",
                                         (code.upper(), name.strip(), active)).lastrowid
                    con.execute("INSERT INTO registers(location_id,name) VALUES(?,'Main counter')", (target,))
                elif not con.execute("UPDATE locations SET code=?,name=?,active=? WHERE id=?",
                                     (code.upper(), name.strip(), active, target)).rowcount:
                    return error("Location not found.", 404)
                if "storefront_selectable" in body:
                    selectable = body["storefront_selectable"]
                    if type(selectable) is not bool:
                        raise ValueError("Choose whether to offer this store at website checkout.")
                    settings = staff.location_settings(con, target)
                    before = settings.get("storefront_selectable", True)
                    if selectable != before:
                        settings["storefront_selectable"] = selectable
                        con.execute("UPDATE locations SET settings=? WHERE id=?", (json.dumps(settings), target))
                        audit(con, "locations", target, "storefront_selectable", str(before), str(selectable))
                if "contacts" in body:
                    save_contacts(con, target, body["contacts"])
                audit(con, "locations", target, "profile", None, json.dumps({"code": code.upper(), "name": name.strip(), "active": active}))
        except sqlite3.IntegrityError:
            return error("That location code is already in use.", 409)
        except ValueError as exc:
            return error(str(exc))
        return {"ok": True, "id": target}

    @app.get("/api/admin/registers")
    async def list_registers(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            rows = [{**dict(row), "settings": json.loads(row["settings"])} for row in con.execute(
                "SELECT id,name,active,settings FROM registers WHERE location_id=? ORDER BY id", (user().location,))]
            effective = pos.read_settings(con, location=user().location)
            inherited = {key: effective.get(key, value[0]) for key,value in receipt_printing.SETTINGS.items()}
        return {"rows": rows, "inherited": inherited}

    @app.post("/api/admin/registers")
    async def save_register(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            name, settings, target = body.get("name"), body.get("settings"), body.get("id")
            location = user().location
            active = body.get("active", True)
            if getattr(pos, "LIVE_DEMO", False) and target in (1, 2) and not active:
                return error("The sample registers must stay active.", 403)
            if (location is None or not isinstance(name, str) or not 1 <= len(name.strip()) <= 100
                    or not isinstance(settings, dict) or settings.keys() - receipt_printing.SETTINGS.keys()
                    or any(not isinstance(value, str) or len(value) > 200 for value in settings.values())
                    or (target is not None and type(target) is not int) or type(active) is not bool):
                raise ValueError("Choose a location and enter valid register settings.")
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                receipt_printing.configuration({**pos.read_settings(con, location=location), **settings})
                if target is None:
                    target = con.execute("INSERT INTO registers(location_id,name,settings,active) VALUES(?,?,?,?)",
                                         (location,name.strip(),json.dumps(settings),active)).lastrowid
                elif not con.execute("UPDATE registers SET name=?,settings=?,active=? WHERE id=? AND location_id=?",
                                     (name.strip(),json.dumps(settings),active,target,location)).rowcount:
                    return error("Register not found at this location.", 404)
                audit(con, "registers", target, "profile", None, name.strip())
        except sqlite3.IntegrityError:
            return error("That register name is already in use at this location.", 409)
        except ValueError as exc:
            return error(str(exc))
        return {"ok": True, "id": target}

    manager_keys = {"shop_addr1", "shop_addr2", "shop_phone", "hours", "display_time_zone"} | delivery_routing.SETTINGS.keys()
    admin_keys = manager_keys | pos.CHECKOUT_SETTINGS.keys() | receipt_printing.SETTINGS.keys() | {"manager_discount_limit", "manager_refund_limit"}

    @app.api_route("/api/location/settings", methods=["GET", "POST"])
    async def branch_settings(request: Request):
        if denied := await pos.guard(request):
            return denied
        location = pos.branch_id()
        if location is None:
            return error("Select a location.")
        keys = admin_keys if user().admin else manager_keys
        if request.method == "GET":
            with closing(pos.get_db()) as con:
                values = pos.read_settings(con, location=location)
                values["display_time_zone"] = values["time_zone"]
                overrides = staff.location_settings(con, location)
                inherited = pos.read_settings(con)
                if location != 1:
                    for key in ("shop_addr1","shop_addr2","shop_phone","receipt_address","receipt_queue"):
                        inherited[key] = ""
                    inherited["receipt_mode"] = "disabled"
                inherited["display_time_zone"] = overrides.get("timeclock_zone") or local_time.DEFAULT_ZONE
            defaults = {**pos.SETTING_DEFAULTS, "display_time_zone": ("", "Local time zone (IANA)", "text"), "hours": ("", "Business hours", "text"),
                        "manager_discount_limit": ("", "Manager discount limit per order ($)", "money"),
                        "manager_refund_limit": ("", "Non-admin refund limit per collection ($)", "money")}
            return {key: {"value": values.get(key, defaults.get(key, ("",))[0]),
                          "label": defaults.get(key, ("", key, ""))[1],
                          "source": "location" if key in overrides else "inherited",
                          "inherited_value": inherited.get(key, defaults.get(key, ("",))[0])} for key in sorted(keys)}
        try:
            body = await data(request)
            inherit = body.pop("_inherit", [])
            if (not isinstance(inherit,list) or any(not isinstance(key,str) for key in inherit)
                    or set(inherit) - keys or set(inherit) & body.keys()):
                return error("Choose valid inherited settings for this role.", 403)
            if body.keys() - keys:
                return error("This role cannot change those settings.", 403)
            values = {}
            for key, value in body.items():
                if key == "delivery_zip_prices":
                    values[key] = delivery_routing.normalize_zip_prices(value)
                    continue
                if not isinstance(value, str) or len(value) > 500:
                    raise ValueError("Location settings must be text of up to 500 characters.")
                values[key] = value.strip()
            for key in values.keys() & {"tax_delivery", "credit_card_fee_enabled", "tax_credit_card_fee", "delivery_distance_enabled", "delivery_zip_enabled", "receipt_cut"}:
                values[key] = order_pricing.checkbox(values[key])
            if "display_time_zone" in values:
                values["display_time_zone"] = local_time.zone_name(values["display_time_zone"])
            if "tax_rate" in values:
                values["tax_rate"] = str(order_pricing.rate(values["tax_rate"], "Sales tax rate"))
            for key in ("manager_discount_limit", "manager_refund_limit"):
                if values.get(key):
                    values[key] = str(order_pricing.amount(values[key], key.replace("_", " ")))
            if "wire_service_fee" in values:
                values["wire_service_fee"] = order_pricing.wire_service_fee_setting(values["wire_service_fee"])
            if "credit_card_fee_rate" in values:
                values["credit_card_fee_rate"] = str(order_pricing.rate(
                    values["credit_card_fee_rate"], "Credit-card fee", order_pricing.MAX_CREDIT_FEE_RATE, order_pricing.CENT))
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                old = staff.location_settings(con, location)
                updated = {key:value for key,value in old.items() if key not in inherit}
                updated.update(values)
                con.execute("UPDATE locations SET settings=? WHERE id=?", (json.dumps(updated), location))
                effective = pos.read_settings(con, location=location)
                delivery_routing.preferences(effective)
                if delivery_routing.enabled(effective):
                    delivery_routing.shop_address(effective)
                if (values.keys() | set(inherit)) & receipt_printing.SETTINGS.keys():
                    receipt_printing.configuration(effective)
                for key in values.keys() | set(inherit):
                    value = updated.get(key)
                    if old.get(key) != value:
                        audit(con, "locations", location, key, old.get(key), value)
        except (ValueError, pos.DecimalException) as exc:
            return error(str(exc))
        return {"ok": True}

    @app.get("/api/production")
    async def production_queue(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            rows = [dict(row) for row in con.execute(f"""SELECT entity_id,increment_id,delivery_date,detail_status,
                shipping_name,card_message,design_notes,{pos.order_ticket.PRINTED_SQL} AS ticket_is_printed
                FROM orders WHERE NOT {pos.fsn_orders.rejected_order()} AND (? IS NULL OR coalesce(fulfillment_location_id,selling_location_id,1)=?)
                AND NOT is_draft AND lower(coalesce(detail_status,status,'')) NOT IN ('cancelled','canceled','voided','taken/delivered')
                AND NOT EXISTS (SELECT 1 FROM wire_out_orders WHERE entity_id=orders.entity_id)
                ORDER BY delivery_date IS NULL,delivery_date,entity_id DESC LIMIT 100""", (pos.branch_id(), pos.branch_id()))]
            for row in rows:
                row["items"] = [dict(item) for item in con.execute(
                    "SELECT name,variant,qty FROM order_items WHERE entity_id=? AND NOT voided ORDER BY line_no", (row["entity_id"],))]
        return {"rows": rows}

    @app.post("/api/production/{eid}/ready")
    async def production_ready(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("""SELECT detail_status,status,is_draft FROM orders WHERE entity_id=?
                AND NOT EXISTS (SELECT 1 FROM wire_out_orders WHERE entity_id=orders.entity_id)""", (eid,)).fetchone()
            if not row or row["is_draft"] or any((row[key] or "").lower() in financials.CANCELLED | {"taken/delivered", "out for delivery"}
                                                for key in ("detail_status", "status")):
                return error("This order cannot be marked ready.", 409)
            if con.execute(f"SELECT {pos.fsn_orders.rejected_order()} FROM orders WHERE entity_id=?", (eid,)).fetchone()[0]:
                return error("A rejected FSN order cannot be marked ready.", 409)
            con.execute("UPDATE orders SET detail_status='Ready for Delivery' WHERE entity_id=?", (eid,))
            audit(con, "orders", eid, "detail_status", row["detail_status"], "Ready for Delivery")
            pos.save_version(con, eid, staff.actor(), "status")
        return {"ok": True}

    @app.get("/api/dispatch/drivers")
    async def delivery_drivers(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            rows = [dict(row) for row in con.execute("""SELECT a.id,a.name FROM staff_accounts a
                JOIN staff_locations g ON a.id=g.staff_id WHERE a.active AND g.location_id=? AND g.grant_name='driver'
                ORDER BY a.name""", (pos.branch_id(),))]
        return {"rows": rows}

    @app.post("/api/dispatch/{eid}/driver")
    async def assign_delivery(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        driver = body.get("driver_id")
        if type(driver) is not int:
            return error("Choose a driver.")
        with closing(pos.get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            order = con.execute(f"""SELECT coalesce(fulfillment_location_id,selling_location_id,1) location FROM orders
                WHERE entity_id=? AND {pos.DELIVERY_TYPES_SQL} AND NOT is_draft AND shipping_addr_raw IS NOT NULL
                AND lower({pos.DELIVERY_STATUS_SQL}) NOT IN ('cancelled','canceled','voided','taken/delivered')""", (eid,)).fetchone()
            if not order or not user().allows("dispatch", order["location"]):
                return error("Delivery is unavailable.", 409)
            if not con.execute("""SELECT 1 FROM staff_locations g JOIN staff_accounts a ON a.id=g.staff_id
                WHERE a.active AND g.staff_id=? AND g.location_id=? AND g.grant_name='driver'""", (driver, order["location"])).fetchone():
                return error("Choose an active driver at the fulfillment location.")
            if pos.delivery_log.dispatch.membership(con, eid):
                return error("Manage this ticket on the Master Delivery List.", 409)
            old = con.execute("SELECT driver_id,outcome FROM delivery_assignments WHERE entity_id=?", (eid,)).fetchone()
            if (old and old["outcome"] == "delivered") or con.execute(f"""SELECT 1 FROM orders
                    WHERE entity_id=? AND ({pos.delivery_log.PAPER_LINK} OR EXISTS (
                        SELECT 1 FROM delivery_log_proof WHERE entity_id=orders.entity_id))""", (eid,)).fetchone():
                return error("This stop has already been delivered.", 409)
            con.execute("""INSERT INTO delivery_assignments(entity_id,driver_id,updated_at) VALUES(?,?,?)
                ON CONFLICT(entity_id) DO UPDATE SET driver_id=excluded.driver_id, outcome='assigned',note=NULL,
                actual_miles=NULL,updated_at=excluded.updated_at""",
                        (eid, driver, pos.now_iso()))
            audit(con, "delivery_assignments", eid, "driver", old[0] if old else None, driver)
        return {"ok": True}

    @app.post("/api/dispatch/{eid}/instructions")
    async def update_stop_instructions(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        instructions = (await data(request)).get("instructions")
        if not isinstance(instructions, str) or len(instructions) > 1000:
            return error("Enter up to 1,000 characters of delivery instructions.")
        with closing(pos.get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(f"""SELECT delivery_instructions FROM orders WHERE entity_id=? AND NOT {pos.delivery_log.PAPER_LINK}
                AND coalesce(fulfillment_location_id,selling_location_id,1)=? AND {pos.DELIVERY_TYPES_SQL} AND NOT is_draft
                AND lower({pos.DELIVERY_STATUS_SQL}) NOT IN ('cancelled','canceled','voided','taken/delivered')""",
                (eid, user().location)).fetchone()
            if not row:
                return error("This stop cannot be edited.", 409)
            con.execute("UPDATE orders SET delivery_instructions=? WHERE entity_id=?", (instructions.strip(),eid))
            audit(con, "orders", eid, "delivery_instructions", row["delivery_instructions"], instructions.strip())
            pos.save_version(con, eid, staff.actor(), "delivery_instructions")
        return {"ok": True}

    @app.get("/api/driver/stops")
    async def driver_stops(request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            rows = [dict(row) for row in con.execute(f"""SELECT o.entity_id, o.increment_id,o.delivery_date,
                o.shipping_name,o.shipping_addr_raw,o.delivery_instructions,o.recipient_text,o.recipient_lines,d.outcome,d.note,d.actual_miles,
                coalesce(o.fulfillment_location_id,o.selling_location_id,1) location FROM delivery_assignments d JOIN orders o USING(entity_id)
                WHERE d.driver_id=? AND coalesce(o.fulfillment_location_id,o.selling_location_id,1)=? AND NOT o.is_draft
                AND NOT EXISTS (SELECT 1 FROM delivery_log_paper p WHERE p.entity_id=o.entity_id)
                AND lower({pos.DELIVERY_STATUS_SQL}) NOT IN ('cancelled','canceled','voided')
                AND (d.outcome<>'delivered' OR date(d.updated_at)=date('now')) ORDER BY o.delivery_date,o.entity_id""",
                (user().id, pos.branch_id()))]
            for row in rows:
                row["recipient_name"] = "\n".join(print_contacts.identity_lines(row, "recipient")) or None
                row["display_address"] = "\n".join(print_contacts.postal_lines(row["shipping_addr_raw"])) or None
                row.pop("recipient_lines")
                contact = re.search(r"\(?\d{3}\)?[-. ]?\d{3}[-. ]?\d{4}", row.pop("recipient_text") or "")
                row["phone"] = contact[0] if contact else None
                row["directions_origin"] = pos.directions_origin(con, row.pop("location"))
        return {"rows": rows}

    @app.post("/api/driver/stops/{eid}")
    async def driver_outcome(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        outcome, note = body.get("outcome"), body.get("note") or ""
        if outcome not in ("attempted", "delivered") or not isinstance(note, str) or len(note) > 500 or (outcome == "attempted" and not note.strip()):
            return error("Choose delivered or enter a note for the attempted delivery.")
        try:
            actual_miles = delivery_routing.reported_miles(body.get("actual_miles")) if outcome == "delivered" else None
        except ValueError as exc:
            return error(str(exc))
        with closing(pos.get_rw()) as con, con:
            con.execute("BEGIN IMMEDIATE")
            if pos.delivery_log.dispatch.membership(con, eid):
                return error("Complete this ticket in the driver route.", 409)
            row = con.execute(f"""SELECT d.outcome,EXISTS (SELECT 1 FROM delivery_log_paper p WHERE p.entity_id=o.entity_id) AS linked
                FROM delivery_assignments d JOIN orders o USING(entity_id)
                WHERE o.entity_id=? AND d.driver_id=? AND coalesce(o.fulfillment_location_id,o.selling_location_id,1)=?
                AND NOT o.is_draft AND lower({pos.DELIVERY_STATUS_SQL}) NOT IN ('cancelled','canceled','voided')""",
                (eid, user().id, pos.branch_id())).fetchone()
            if not row:
                return error("Assigned stop not found.", 404)
            if row["outcome"] == "delivered" or row["linked"]:
                return {"ok": True} if outcome == "delivered" else error("This stop has been delivered.", 409)
            stamp = pos.now_iso()
            con.execute("UPDATE delivery_assignments SET outcome=?,note=?,updated_at=?,actual_miles=? WHERE entity_id=?",
                        (outcome, note.strip(), stamp, actual_miles, eid))
            if outcome == "delivered":
                con.execute("UPDATE orders SET detail_status='Taken/Delivered' WHERE entity_id=?", (eid,))
                fsn_orders.queue_delivery(con, eid, stamp)
                pos.save_version(con, eid, staff.actor(), "delivery")
            audit(con, "delivery_assignments", eid, "outcome", row["outcome"], outcome)
            if actual_miles is not None:
                audit(con, "delivery_assignments", eid, "actual_miles", None, actual_miles)
        return {"ok": True}

    register_transfer(app, pos, data, user, audit)
    register_collections(app, pos, data, user, audit)


def register_transfer(app, pos, data, user, audit):
    def transfer_inputs(con, eid, target, u, source):
        if type(target) is not int or not u.allows("approvals", target):
            raise ValueError("Choose a different location you can manage.")
        if not con.execute("SELECT 1 FROM locations WHERE id=? AND active=1", (target,)).fetchone():
            raise ValueError("Choose an active fulfillment location.")
        order = con.execute(f"""SELECT coalesce(fulfillment_location_id,selling_location_id,1) fulfillment, shipping_addr_raw,
            delivery_charge,order_type,channel_suffix,detail_status,status,{pos.delivery_log.PAPER_LINK} AS linked
            FROM orders WHERE entity_id=?""", (eid,)).fetchone()
        if not order or not u.allows("approvals", order["fulfillment"]):
            raise ValueError("You need approval access at the current origin store.")
        if order["fulfillment"] != source:
            raise ValueError("The origin store changed. Reopen the ticket and review the transfer.")
        if target == source:
            raise ValueError("Choose a different origin store.")
        if order["linked"] or any((order[key] or "").lower() in financials.CANCELLED | {"taken/delivered", "out for delivery"}
               for key in ("detail_status", "status")):
            raise ValueError("An order in transit or closed cannot be transferred.")
        return order, pos.read_settings(con, location=target)

    @app.post("/api/fulfillment/{eid}/quote")
    async def preview_transfer(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            target = body.get("location_id")
            with closing(pos.get_db()) as con:
                order, settings = transfer_inputs(con, eid, target, user(), body.get("source_location_id", user().location))
            destination = order["shipping_addr_raw"]
            if not delivery_routing.is_delivery({**dict(order), "shipping_address": destination}):
                return {"route_required": False}
            if not destination or not delivery_routing.enabled(settings):
                return {"route_required": False, "warning": "Review delivery pricing at the new location."}
            origin = delivery_routing.shop_address(settings)
            address = delivery_routing.address(destination)
            prices = delivery_routing.prices_for(settings, address)
            warning = None
            try:
                distances = await run_in_threadpool(delivery_routing.driving_distances,
                    pos.google_api_key("routes"), origin, address)
            except delivery_routing.RouteError as exc:
                distances, warning = delivery_routing.NO_ROUTE, str(exc)
            quote = delivery_routing.estimate(prices, *distances)
            if quote["requires_override"] and not warning:
                warning = f"Destination is outside the {quote['cutoff_miles']:g}-mile cutoff."
            return {**quote, "route_required": True, "warning": warning,
                    "token": delivery_routing.make_quote(pos.SECRET, prices, origin, address, distances, location=target),
                    "original_charge": order["delivery_charge"]}
        except ValueError as exc:
            return error(str(exc))

    @app.post("/api/fulfillment/{eid}/transfer")
    async def transfer_fulfillment(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            reason = body.get("reason")
            if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
                raise ValueError("Enter the reason for the fulfillment transfer.")
            target = body.get("location_id")
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                order, settings = transfer_inputs(con, eid, target, user(), body.get("source_location_id", user().location))
                if pos.delivery_log.dispatch.membership(con, eid):
                    raise ValueError("Return this ticket to the master list before transferring it.")
                if body.get("confirmed") is not True and delivery_routing.is_delivery({**dict(order), "shipping_address": order["shipping_addr_raw"]}):
                    raise ValueError("Confirm the delivery review before transferring.")
                route = None
                if order["shipping_addr_raw"]:
                    route = delivery_routing.checkout_quote({**dict(order), "shipping_address": order["shipping_addr_raw"],
                        "delivery_route_quote": body.get("token"), "delivery_route_override": body.get("confirmed")},
                        settings, pos.SECRET, location=target)
                if route and route["charge"] != order["delivery_charge"] and body.get("confirmed") is not True:
                    raise ValueError("Review the changed delivery quote before transferring.")
                con.execute("UPDATE orders SET fulfillment_location_id=?, estimated_round_trip_miles=? WHERE entity_id=?",
                            (target, route["round_trip_miles"] if route else None, eid))
                con.execute("DELETE FROM delivery_assignments WHERE entity_id=?", (eid,))
                audit(con, "orders", eid, "fulfillment_location_id", order["fulfillment"], target)
                audit(con, "orders", eid, "fulfillment_transfer_reason", None, reason.strip())
                if route:
                    audit(con, "orders", eid, "fulfillment_transfer_route", order["delivery_charge"],
                          json.dumps({"charge": route["charge"], "one_way_miles": route["one_way_miles"],
                                      "round_trip_miles": route["round_trip_miles"], "override": route["requires_override"]}))
                pos.save_version(con, eid, staff.actor(), "fulfillment_transfer")
        except ValueError as exc:
            return error(str(exc))
        return {"ok": True}


def register_collections(app, pos, data, user, audit):
    def account_invoices(report, customer_id):
        if isinstance(customer_id, str) and re.fullmatch(r"guest:[a-f0-9]{24}", customer_id):
            key = customer_id
        else:
            try:
                customer_id = int(customer_id)
            except (TypeError, ValueError):
                return None
            key = customer_accounts.account_key(report.accounts.aliases.get(customer_id, customer_id))
        if key not in report.accounts.profiles:
            return None
        invoices = report.open_invoices(key)
        return report, key, invoices, report.account_totals(key, invoices)

    @app.get("/api/collections/open-accounts")
    async def collection_due_accounts(request: Request):
        if denied := await pos.guard(request):
            return denied
        def load():
            with pos.CUSTOMER_DIRECTORY.read(pos.DB) as con:
                actor = user()
                return receivables.collection_accounts(con, directory=pos.CUSTOMER_DIRECTORY, location=actor.location,
                    company=staff.authorized(actor, "company_receivables"))
        return await run_in_threadpool(load)

    @app.get("/api/collections/accounts")
    async def search_collection_accounts(request: Request):
        if denied := await pos.guard(request):
            return denied
        query = (request.query_params.get("q") or "").strip()
        if not 2 <= len(query) <= 120:
            return error("Enter 2 to 120 characters to search for a customer.")

        def load():
            with pos.CUSTOMER_CONTACTS.read(pos.DB) as con:
                matches = pos.CUSTOMER_CONTACTS.profiles(con).search(query, registered_only=True, limit=10)
                fields = ("customer_id", "name", "company", "email", "phone")
                return {"rows": [{field: profile.get(field) for field in fields} for _, profile in matches]}
        return await run_in_threadpool(load)

    def account_open_invoices(customer_id):
        with pos.CUSTOMER_DIRECTORY.read(pos.DB) as con:
            account = account_invoices(pos.CUSTOMER_DIRECTORY.due_report(con), customer_id)
            credit_balance = pos.store_credit.balance(con, account[0].accounts.profiles[account[1]].get("customer_id")) if account else 0
        if not account:
            return error("Customer account not found.", 404)
        report, key, invoices, totals = account
        unallocated = sum(row["open_balance"] for row in report.late_fees.get(key, ()))
        fields = ("entity_id", "increment_id", "business_date", "house_account_due_date", "open_balance")
        return {**financials.public_money(totals), "store_credit_balance": credit_balance / 100, "payable_balance": (totals["open_balance"] - unallocated) / 100,
                "rows": [financials.public_money({field: row[field] for field in fields}) for row in invoices]}

    @app.get("/api/collections/accounts/{customer_id}")
    async def collection_account_invoices(customer_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(account_open_invoices, customer_id)

    def account_invoice_details(customer_id, eid):
        with pos.CUSTOMER_DIRECTORY.read(pos.DB) as con:
            account = account_invoices(pos.CUSTOMER_DIRECTORY.due_report(con), customer_id)
            if not account:
                return error("Customer account not found.", 404)
            report, _, invoices, _ = account
            invoice = next((row for row in invoices if row["entity_id"] == eid), None)
            if invoice is None:
                return error("Open invoice not found for this account.", 404)
            order = report.raw_orders[eid]
            recipient = print_contacts.order_contact(order, "recipient")
            items = [dict(row) for row in con.execute(
                "SELECT name,variant,qty,price,subtotal,discount,tax,row_total FROM order_items "
                "WHERE entity_id=? AND coalesce(voided,0)=0 ORDER BY line_no,id", (eid,))]
            amounts = ("tax", "invoice_total", "collected", "written_off", "open_balance")
            totals = {key: invoice.get(key) for key in amounts}
            totals.update({key: financials.cents(order.get(source)) for key, source in (
                ("subtotal", "subtotal"), ("discount", "pos_discount"), ("delivery_charge", "delivery_charge"),
                ("wire_out_fee", "wire_out_fee"), ("cc_fee", "cc_fee"), ("tips", "tips"))})
            return {"entity_id": eid, "increment_id": invoice["increment_id"],
                    "recipient": "\n".join(recipient.postal), "items": items,
                    "totals": financials.public_money(totals)}

    @app.get("/api/collections/accounts/{customer_id}/invoices/{invoice_id}")
    async def collection_account_invoice_details(customer_id: str, invoice_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(account_invoice_details, customer_id, invoice_id)

    def account_payment_inputs(body):
        payer = body.get("payer", "")
        if not isinstance(payer,str) or len(payer)>100 or not payer.isprintable():
            raise ValueError("Enter a payer name on one line, up to 100 characters.")
        method = payment_types.tender_code(body.get("method"))
        if not method:
            raise ValueError("Choose a payment type.")
        amount = financials.cents(order_pricing.amount(body.get("amount"), "Payment amount"))
        if not amount or amount > (2**53 - 1) // 2:
            raise ValueError("Enter a positive payment amount within the supported range.")
        return method, amount

    def account_quote(con, customer_id, method, amount, location, register, check_number=None, *, report=None, invoice_allocations=None, waive=False, online=False):
        payment_types.validate_tender(con, method)
        account = account_invoices(report or receivables.Receivables(con, financials.OrderLedger(con)), customer_id)
        if not account:
            return error("Customer account not found.", 404)
        report, key, invoices, totals = account
        unallocated = sum(row["open_balance"] for row in report.late_fees.get(key, ()))
        payable = max(totals["open_balance"] - unallocated, 0)
        if not online and con.execute("SELECT 1 FROM payment_requests WHERE target=? AND pending IS NOT NULL",(key,)).fetchone():
            return error("Verify the pending online account payment before collecting more.",409)
        excess = max(amount - payable, 0)
        credit_customer = report.accounts.profiles[key].get("customer_id")
        if excess and getattr(pos,'cardpointe_test_accounts',None) and pos.cardpointe_test_accounts.is_test_account(con,credit_customer):
            return error('Overpayments and store credit are unavailable for sandbox test accounts.',409)
        available_credit = pos.store_credit.balance(con, credit_customer)
        if excess and (unallocated or not credit_customer or method == pos.store_credit.METHOD or payable == 0):
            return error("Payment exceeds the verified invoice balance that can be collected here. Review the customer and remaining charges before issuing store credit.", 409)
        if method == pos.store_credit.METHOD and amount > available_credit:
            return error("Payment exceeds the customer's available store credit.", 409)
        applied = amount - excess
        selected = None
        if invoice_allocations is not None:
            # Exact cents are authoritative, and the quote hash binds the selected
            # invoice IDs, amounts, and the current account-wide ledger state.
            if not isinstance(invoice_allocations, list) or not invoice_allocations or len(invoice_allocations) > len(invoices):
                return error("Choose one or more open invoices for this account.", 409)
            balances = {row["entity_id"]: row["open_balance"] for row in invoices}
            selected = {}
            for allocation in invoice_allocations:
                if not isinstance(allocation, dict) or set(allocation) != {"entity_id", "cents"}:
                    return error("Enter valid invoice allocations.", 400)
                eid, cents = allocation["entity_id"], allocation["cents"]
                if type(eid) is not int or type(cents) is not int or cents <= 0:
                    return error("Enter positive invoice amounts in cents.", 400)
                if eid in selected or eid not in balances or cents > balances[eid]:
                    return error("Selected invoice is duplicated, unavailable, or exceeds its open balance.", 409)
                selected[eid] = cents
            if sum(selected.values()) != applied:
                return error("Invoice allocations must equal the amount applied. Store credit is available only after all payable invoices are covered.", 409)
        settings = pos.read_settings(con, location=location, register=register)
        if type(waive) is not bool or waive and method != "credit_card":
            raise ValueError("Only credit payments can waive the card fee.")
        fee_rate = order_pricing.configured_credit_fee_rate(settings) if method == "credit_card" and not waive else order_pricing.ZERO
        tax_card_fee = method == "credit_card" and order_pricing.configured_credit_fee_tax(settings)
        fee = financials.cents(order_pricing.credit_card_fee(Decimal(amount) / 100, fee_rate))
        remaining, allocations = applied, []
        for invoice in invoices:
            if invoice["open_balance"] <= 0:
                continue
            eid = invoice["entity_id"]
            principal = selected.get(eid, 0) if selected is not None else min(remaining, invoice["open_balance"])
            if not principal:
                continue
            fee_part = fee * (applied - remaining + principal) // applied - fee * (applied - remaining) // applied
            remaining -= principal
            fee_tax = 0
            if fee_part and tax_card_fee:
                if invoice["tax"] is None:
                    return error("The invoice tax is unverified. Verify it before recording a credit-card fee, or use another payment method.", 409)
                if invoice["tax"] > 0:
                    raw = report.raw_orders[eid]
                    recorded = re.fullmatch(r"(?:Default\s*-\s*)?(\d+(?:\.\d+)?)\s*%?",
                                            str(raw.get("report_tax_rate") or "").strip(), re.IGNORECASE)
                    rate = recorded[1] if recorded else None
                    if rate is None:
                        sale = pos.read_settings(con, location=invoice["selling_location_id"])
                        rate = sale.get("tax_rate", pos.CHECKOUT_SETTINGS["tax_rate"][0])
                    tax_rate = order_pricing.rate(rate, "Sales tax rate")
                    fee_tax = financials.cents(fee_part * tax_rate / 10000)
            allocations.append({"entity_id": eid, "increment_id": invoice["increment_id"], "cents": principal,
                                "fee_cents": fee_part, "fee_tax_cents": fee_tax})
            if not remaining:
                break
        tax = sum(row["fee_tax_cents"] for row in allocations)
        result = {"name": totals["name"], "cents": amount, "fee_cents": fee, "fee_tax_cents": tax,
                  "total_cents": amount + fee + tax, "balance_cents": totals["open_balance"] - applied, "check_number": check_number,
                  "applied_cents": applied, "store_credit_cents": excess, "credit_customer": credit_customer,
                  "available_credit_cents": available_credit,
                  "allocations": allocations}
        if selected is not None:
            result["manual_allocation"] = True
        evidence = (customer_id, key, location, register, method, str(fee_rate), tax_card_fee, result,
                    [(row["entity_id"], row["revision"], row["open_balance"]) for row in invoices])
        return {**result, "quote_hash": sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()}

    @app.post("/api/collections/accounts/{customer_id}/quote")
    async def quote_account_collection(customer_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            method, amount = account_payment_inputs(body)
            check_number = payment_types.check_number(body.get("check_number"), method)
            customer_id = int(customer_id) if customer_id.isdecimal() else customer_id
            u = user()
            if u.location is None:
                return error("Select a collecting location.")
            def quote():
                with closing(pos.get_db()) as con, con:
                    con.execute("BEGIN")
                    return account_quote(con, customer_id, method, amount, u.location, u.register, check_number,
                                         invoice_allocations=body.get("invoice_allocations"), waive=body.get("waive_credit_card_fee",False))
            return await run_in_threadpool(quote)
        except (ValueError, pos.DecimalException) as exc:
            return error(str(exc))

    def collection_sandbox_preflight(customer_id, body, u, *, sandbox_ledger=False):
        method, amount = account_payment_inputs(body)
        key = body.get("request_key")
        if method != "credit_card" or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
            raise ValueError("Choose credit card and a unique sandbox reference.")
        customer_id = int(customer_id) if customer_id.isdecimal() else customer_id
        with closing(pos.get_db()) as con:
            con.execute("BEGIN")
            if not con.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active", (u.register,u.location)).fetchone():
                return error("Select an active collecting register.")
            if con.execute("SELECT 1 FROM account_collection_requests WHERE request_key=?", (key,)).fetchone():
                return error("Collection already recorded.",409)
            quote = account_quote(con,customer_id,method,amount,u.location,u.register,
                                  invoice_allocations=body.get("invoice_allocations"), waive=body.get("waive_credit_card_fee",False))
            if isinstance(quote,JSONResponse):
                return quote
            if quote["quote_hash"] != body.get("quote_hash"):
                return error("Review the updated account payment total.",409)
            if quote["store_credit_cents"] or not quote["allocations"]:
                return error("Sandbox collections currently exclude overpayments.",409)
            if sandbox_ledger:
                if len(quote['allocations'])!=1:
                    return error('Sandbox account payments currently support one test invoice at a time.',409)
                pos.cardpointe_test_accounts.validate_allocations(con,customer_id,quote['allocations'])
            for allocation in quote["allocations"]:
                if pos.order_removal.pending(con,allocation["entity_id"]):
                    return error("An allocated invoice has a pending removal.",409)
            digest = gateway_checkout.collection_digest(customer_id,key,u,quote["quote_hash"])
            return {"ok":True,"checkout_key":key,"context_hash":digest,
                    "amount_cents":quote["total_cents"],"charged":False,"saved":False}

    @app.post("/api/collections/accounts/{customer_id}/cardpointe/preflight")
    async def collection_cardpointe_preflight(customer_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        ledger=getattr(pos,'cardpointe_sandbox_account_enabled',lambda:False)()
        if denied := (pos.sandbox_collection_guard(request) if ledger else pos.sandbox_admin(request)):
            return denied
        try:
            return await run_in_threadpool(collection_sandbox_preflight,customer_id,await data(request),user(),sandbox_ledger=ledger)
        except (ValueError,pos.DecimalException) as exc:
            return error(str(exc))

    @app.post("/api/collections/accounts/{customer_id}/cardpointe/uat-submit")
    async def collection_cardpointe_submit(customer_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        ledger=getattr(pos,'cardpointe_sandbox_account_enabled',lambda:False)()
        if denied := (pos.sandbox_collection_guard(request) if ledger else pos.sandbox_admin(request)):
            return denied
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return error("Same-origin HTTPS request required.",403)
        payload = await data(request)
        if set(payload) != {"order","token","expiry"} or not isinstance(payload["order"],dict):
            return error("Send a test collection and token.")
        try:
            u = user()
            if ledger:
                return await run_in_threadpool(pos.sandbox_collection_submit,customer_id,payload['order'],u,payload['token'],payload['expiry'])
            preflight = await run_in_threadpool(collection_sandbox_preflight,customer_id,payload["order"],u)
            if isinstance(preflight,JSONResponse):
                return preflight
            return await run_in_threadpool(pos.cardpointe_uat_submit,preflight,payload["token"],payload["expiry"],str(u.id))
        except (ValueError,pos.DecimalException) as exc:
            return error(str(exc))

    @app.post("/api/collections/accounts/{customer_id}/cardpointe/uat-terminal")
    async def collection_cardpointe_terminal(customer_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        if denied := pos.sandbox_admin(request):
            return denied
        if request.headers.get("origin") != str(request.base_url).rstrip("/"):
            return error("Same-origin HTTPS request required.",403)
        try:
            u=user()
            preflight=await run_in_threadpool(collection_sandbox_preflight,customer_id,await data(request),u)
            if isinstance(preflight,JSONResponse):
                return preflight
            return await run_in_threadpool(pos.cardpointe_terminal_uat_submit,preflight,str(u.id),u.register)
        except (ValueError,pos.DecimalException) as exc:
            return error(str(exc))

    def record_invoice_payment(con, eid, amount, method, u, key, *, account_request_key=None, fee=0, fee_tax=0, check_number=None):
        if pos.order_removal.pending(con,eid):
            raise ValueError('This order has a removal pending. Complete or cancel it before collecting payment.')
        pos.wire_out.payment_check(pos, con, eid)
        payment_id = con.execute("""INSERT INTO payments(entity_id,method,amount,note,source,collection_location_id,register_id,check_number)
            VALUES(?,?,?,'House-account collection','pos-collection',?,?,?)""", (eid,method,amount/100,u.location,u.register,check_number)).lastrowid
        collection_id = pos.order_numbers.next_collection_id(con)
        if method == pos.store_credit.METHOD:
            invoice = receivables.Receivables(con, financials.OrderLedger(con)).invoice(eid)
            customer_id = int(invoice["account_key"].split(":")[1]) if invoice and str(invoice["account_key"]).startswith("customer:") else None
            pos.store_credit.post(pos, con, customer_id, -amount, source_key=f"use:{collection_id}",
                reference=invoice["increment_id"], entity_id=eid, method=method)
        con.execute("""INSERT INTO invoice_collections
            (id,request_key,entity_id,payment_id,location_id,staff_id,cents,method,collected_at,register_id,account_request_key,fee_cents,fee_tax_cents,check_number)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (collection_id,key,eid,payment_id,u.location,u.id,amount,method,pos.now_iso(),
                                                       u.register,account_request_key,fee,fee_tax,check_number))
        pos.order_numbers.advance_sequence(con, "invoice_collection_id", collection_id + 1)
        audit(con, "orders", eid, "house_account_collection", None,
              json.dumps({"id": collection_id, "location": u.location, "cents": amount, "method": method,
                          "fee_cents": fee, "fee_tax_cents": fee_tax, "check_number": check_number}))
        return collection_id

    # Share native allocations, fee calculations and ledger writes with payment requests.
    pos.request_account_invoices = account_invoices
    pos.request_account_quote = account_quote
    pos.request_invoice_post = record_invoice_payment

    @app.post("/api/collections/accounts/{customer_id}")
    async def collect_account(customer_id: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        return collect_account_body(customer_id,await data(request),user())

    def collect_account_body(customer_id,body,u,*,approved_gateway_attempt=None,gateway_environment='production'):
        try:
            method, amount = account_payment_inputs(body)
            check_number = payment_types.check_number(body.get("check_number"), method)
            customer_id = int(customer_id) if isinstance(customer_id,str) and customer_id.isdecimal() else customer_id
            key, quoted = body.get("request_key"), body.get("quote_hash")
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
                raise ValueError("A unique collection reference is required.")
            if not isinstance(quoted, str) or not re.fullmatch(r"[a-f0-9]{64}", quoted):
                raise ValueError("Review the payment total before recording it.")
            if gateway_environment not in ('production','uat'):
                return error('Invalid payment environment.',400)
            if approved_gateway_attempt is not None and not getattr(pos,
                    'cardpointe_sandbox_ledger_enabled' if gateway_environment=='uat' else 'cardpointe_production_enabled',lambda:False)():
                return error('Payments for this environment are disabled.',403)
            if any(field in body for field in ("gateway_attempt_id","card_token","cardpointe_token")):
                return error("Integrated payment requires the verified payment service.")
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                if pos.gateway_attempts.closed(con, key):
                    return error("Payment reference closed. Review the balance and use a new reference.",409)
                active=con.execute("SELECT id,status,ledger_key FROM gateway_payment_attempts WHERE checkout_key=? AND environment=?",(key,gateway_environment)).fetchall()
                if active and (len(active)!=1 or approved_gateway_attempt!=active[0][0]):
                    return error("Resolve the existing electronic payment before recording this collection.",409)
                if not con.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active", (u.register,u.location)).fetchone():
                    return error("Select an active collecting register.")
                previous = con.execute("SELECT * FROM account_collection_requests WHERE request_key=?", (key,)).fetchone()
                fingerprint = (customer_id,u.location,u.id,u.register,method,amount,quoted)
                if previous:
                    if approved_gateway_attempt is not None and (not active or active[0][1]!="posted" or active[0][2]!="account:"+key):
                        return error("Collection is not linked to the verified processor payment.",409)
                    fields = ("customer_id", "location_id", "staff_id", "register_id", "method", "cents", "quote_hash")
                    if tuple(previous[field] for field in fields) != fingerprint:
                        return error("This collection reference is already in use.", 409)
                    response = json.loads(previous["response"])
                    if response.get("manual_allocation"):
                        expected = [{"entity_id": row["entity_id"], "cents": row["cents"]} for row in response["allocations"]]
                        supplied = body.get("invoice_allocations")
                        if not isinstance(supplied, list) or len(supplied) != len(expected) or any(row not in supplied for row in expected):
                            return error("This collection reference is already in use.", 409)
                    elif body.get("invoice_allocations") is not None:
                        return error("This collection reference is already in use.", 409)
                    pos.store_credit.confirmed(body, response.get("store_credit_cents", 0))
                    cash = pos.cash_tender.quote(method, response['total_cents'], body.get('cash_received')) if response.get('cash_received_cents') is not None or body.get('cash_received') not in (None, '') else {}
                    if any(response.get(field) != cash.get(field) for field in pos.cash_tender.FIELDS) or response.get("check_number") != check_number:
                        return error("This collection reference is already in use.", 409)
                    count = con.execute("SELECT count(*) FROM invoice_collections WHERE account_request_key=?", (key,)).fetchone()[0]
                    if count != len(response["allocations"]):
                        return error("This payment was recorded and one of its invoices has since been removed.", 409)
                    return {**response, "replayed": True}
                if (approved_gateway_attempt is None and method=="credit_card"
                        and getattr(pos,"cardpointe_environment",lambda:'production')()=='uat'):
                    return error("Account card payments are unavailable in sandbox order mode.",409)
                if (approved_gateway_attempt is None and method=="credit_card"
                        and getattr(pos,"cardpointe_production_enabled",lambda:False)()):
                    if not pos.cardpointe_activation_status()["allow_external"] or body.get("external_card_confirmed") is not True:
                        return error("Use integrated card processing, or an explicitly permitted completed external payment.",409)
                report = receivables.Receivables(con, financials.OrderLedger(con))
                quote = account_quote(con, customer_id, method, amount, u.location, u.register, check_number, report=report,
                                      invoice_allocations=body.get("invoice_allocations"), waive=body.get("waive_credit_card_fee",False))
                if isinstance(quote, JSONResponse):
                    return quote
                if quote["quote_hash"] != quoted:
                    return error("The account balance or payment total changed. Review the updated amounts before recording.", 409)
                if approved_gateway_attempt is not None:
                    if method!="credit_card" or quote["store_credit_cents"]:
                        return error("Integrated collection requires credit card without overpayment.",409)
                    gateway_checkout.validate_approved(con,approved_gateway_attempt,checkout_key=key,
                        actor=str(u.id),context_hash=gateway_checkout.collection_digest(customer_id,key,u,quoted),
                        amount_cents=quote["total_cents"],environment=gateway_environment)
                    if gateway_environment=='uat':
                        if len(quote['allocations'])!=1:
                            return error('Sandbox account payments currently support one test invoice at a time.',409)
                        pos.cardpointe_test_accounts.validate_allocations(con,customer_id,quote['allocations'])
                pos.store_credit.confirmed(body, quote["store_credit_cents"])
                cash = pos.cash_tender.quote(method, quote['total_cents'], body.get('cash_received'))
                con.execute("INSERT INTO account_collection_requests VALUES(?,?,?,?,?,?,?,?,'{}')", (key,*fingerprint))
                ids = [record_invoice_payment(con, row["entity_id"], row["cents"], method, u,
                                              "account:" + sha256(f"{key}:{row['entity_id']}".encode()).hexdigest(),
                                              account_request_key=key, fee=row["fee_cents"], fee_tax=row["fee_tax_cents"], check_number=check_number)
                       for row in quote["allocations"]]
                if body.get('waive_credit_card_fee'):
                    audit(con, "invoice_collections", ids[0], "credit_card_fee_waived", None, "1")
                if body.get("payer"):
                    payer=body["payer"]
                    con.execute("""UPDATE payments SET note=? WHERE id IN
                        (SELECT payment_id FROM invoice_collections WHERE account_request_key=?)""",
                        ("House-account collection · "+payer,key))
                con.execute("INSERT INTO collection_receipts(collection_id,status) VALUES(?,'pending')", (ids[0],))
                result = {k: v for k, v in quote.items() if k != "quote_hash"}
                if quote["store_credit_cents"]:
                    pos.store_credit.post(pos, con, quote["credit_customer"], quote["store_credit_cents"],
                        source_key="account:" + key, reference="Account payment", method=method, check_number=check_number)
                pos.cash_tender.collection_save(con, ids[0], cash)
                result.update(ok=True, collection_id=ids[0], **cash)
                con.execute("UPDATE account_collection_requests SET response=? WHERE request_key=?", (json.dumps(result),key))
                if approved_gateway_attempt is not None:
                    gateway_checkout.bind_collection(con,approved_gateway_attempt,key=key,user=u,
                        customer_id=customer_id,quote=quote,environment=gateway_environment)
                if gateway_environment == "production":
                    pos.payment_receipts.queue(pos, con, event=f"collection:{ids[0]}", location=u.location,
                        method=method, cents=quote["total_cents"], reference=f"Account payment #{ids[0]}", group_key=key,
                        customer_id=quote["credit_customer"], accounts=report.accounts, allocations=quote["allocations"],
                        credit=quote["store_credit_cents"], fee=quote["fee_cents"], fee_tax=quote["fee_tax_cents"])
            return result
        except (ValueError, LookupError, pos.DecimalException) as exc:
            return error(str(exc))

    @app.post("/api/collections/accounts/{customer_id}/cardpointe/production/preflight")
    async def production_collection_preflight(customer_id: str,request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=pos.production_payment_guard(request,"collect"): return denied
        try:
            result = await run_in_threadpool(collection_sandbox_preflight,customer_id,await data(request),user())
            return await run_in_threadpool(pos.remember_production_quote, result, "collection")
        except (ValueError,pos.DecimalException) as exc:
            return error(str(exc))

    @app.post("/api/collections/accounts/{customer_id}/cardpointe/production/submit")
    async def production_collection_payment(customer_id: str,request: Request):
        if denied:=await pos.guard(request): return denied
        if denied:=pos.production_payment_guard(request,"collect"): return denied
        payload = {}
        try:
            payload = await data(request)
            body,token,expiry=pos.production_payment_payload(payload)
            result = await run_in_threadpool(pos.production_collection_submit,customer_id,body,user(),token,expiry,request.query_params.get("terminal")=="1")
        except (ValueError,pos.DecimalException) as exc:
            result = error(str(exc))
        return await run_in_threadpool(pos.record_production_failure, result, payload.get("checkout"), "collection")

    # Private adapters for the qualified production orchestration service.
    pos.gateway_account_preflight=collection_sandbox_preflight
    pos.gateway_account_post=collect_account_body

    @app.get("/api/collections/lookup")
    async def lookup_collection(request: Request):
        if denied := await pos.guard(request):
            return denied
        reference = (request.query_params.get("reference") or "").strip()
        if not reference or len(reference) > 100 or pos.branch_id() is None:
            return error("Enter the invoice number and select a collecting location.")
        with closing(pos.get_db()) as con:
            matches = con.execute("SELECT entity_id FROM orders WHERE increment_id=? LIMIT 2", (reference,)).fetchall()
        if len(matches) != 1:
            return error("A unique invoice could not be found for that number.", 404)
        return await invoice_for_collection(matches[0][0], request)

    @app.get("/api/collections/{eid}")
    async def invoice_for_collection(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        if pos.branch_id() is None:
            return error("Select a collecting location.")
        invoice = await run_in_threadpool(pos.receivable_invoice, eid)
        if isinstance(invoice, JSONResponse):
            return invoice
        result = {key: invoice[key] for key in ("entity_id", "increment_id", "name", "open_balance", "review_reason")}
        account_key = invoice["account_key"] or ""
        if account_key.startswith("customer:"):
            result["customer_id"] = int(account_key.removeprefix("customer:"))
        return result

    @app.post("/api/collections/{eid}")
    async def collect_invoice(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            key = body.get("request_key")
            method, amount = account_payment_inputs(body)
            check_number = payment_types.check_number(body.get("check_number"), method)
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
                raise ValueError("A unique collection reference is required.")
            location = pos.branch_id()
            u = user()
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                previous = con.execute("SELECT * FROM invoice_collections WHERE request_key=?", (key,)).fetchone()
                if previous:
                    issued = con.execute("SELECT coalesce(sum(cents),0) FROM store_credit_entries WHERE source_key=?", (f"invoice:{previous['id']}",)).fetchone()[0]
                    pos.store_credit.confirmed(body, issued)
                    if tuple(previous[field] for field in ("entity_id","location_id","staff_id","cents","method","register_id","check_number")) != (eid,location,u.id,amount-issued,method,u.register,check_number):
                        return error("This collection reference is already in use.", 409)
                    cash, matches = pos.cash_tender.replay(con, 'payments', previous['payment_id'], method, amount, body.get('cash_received'))
                    if not matches:
                        return error('This collection reference is already in use.', 409)
                    return {"ok": True, "collection_id": previous["id"], "replayed": True, **cash}
                if method=='credit_card' and getattr(pos,'cardpointe_environment',lambda:'production')()=='uat':
                    return error('Account card payments are unavailable in sandbox order mode.',409)
                if method=='credit_card' and getattr(pos,'cardpointe_production_enabled',lambda:False)():
                    if not pos.cardpointe_activation_status()['allow_external'] or body.get('external_card_confirmed') is not True:
                        return error('Use integrated card processing, or an explicitly permitted completed external payment.',409)
                payment_types.validate_tender(con, method)
                ledger = financials.OrderLedger(con)
                report = pos.receivables.Receivables(con, ledger)
                invoice = report.invoice(eid)
                if not invoice or invoice["open_balance"] is None or not invoice["account_key"]:
                    return error("Only a confirmed open house-account invoice can accept a payment.", 409)
                if con.execute("SELECT 1 FROM payment_requests WHERE target=? AND pending IS NOT NULL",(invoice["account_key"],)).fetchone():
                    return error("Verify the pending online payment before collecting more.",409)
                excess = max(amount - invoice["open_balance"], 0)
                try:
                    pos.store_credit.confirmed(body, excess)
                except ValueError as exc:
                    return error(str(exc), 409)
                credit_customer = int(invoice["account_key"].split(":")[1]) if str(invoice["account_key"]).startswith("customer:") else None
                if excess and getattr(pos,'cardpointe_test_accounts',None) and pos.cardpointe_test_accounts.is_test_account(con,credit_customer):
                    return error('Overpayments and store credit are unavailable for sandbox test accounts.',409)
                if excess and (not credit_customer or method == pos.store_credit.METHOD or invoice["open_balance"] <= 0):
                    return error("Link a registered customer and verify the open balance before issuing store credit.", 409)
                if u.register is None:
                    return error("Select an active collecting register.")
                cash = pos.cash_tender.quote(method, amount, body.get('cash_received'))
                collection_id = record_invoice_payment(con, eid, amount - excess, method, u, key, check_number=check_number)
                pos.cash_tender.collection_save(con, collection_id, cash)
                if excess:
                    pos.store_credit.post(pos, con, credit_customer, excess, source_key=f"invoice:{collection_id}",
                        reference=invoice["increment_id"], entity_id=eid, method=method, check_number=check_number)
                con.execute("INSERT INTO collection_receipts(collection_id,status) VALUES(?,'pending')", (collection_id,))
                pos.payment_receipts.queue(pos, con, event=f"collection:{collection_id}", location=location,
                    method=method, cents=amount, reference=f"Account payment #{collection_id}", customer_id=credit_customer,
                    accounts=report.accounts, allocations=[{"entity_id": eid, "increment_id": invoice["increment_id"],
                                                           "cents": amount - excess}], credit=excess)
        except (ValueError, pos.DecimalException) as exc:
            return error(str(exc))
        return {"ok": True, "collection_id": collection_id, **cash}

    @app.get("/api/collections/{eid}/adjustments")
    async def collection_adjustments(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as con:
            invoice = pos.receivables.Receivables(con, financials.OrderLedger(con)).invoice(eid)
            if not invoice:
                return error("House-account invoice not found.", 404)
            rows = [{**row, "method_label": payment_types.label(con, row["method"])} for row in con.execute(
                """SELECT c.id,c.method,c.collected_at,c.cents,c.fee_cents,c.fee_tax_cents,
                c.cents-coalesce(sum(a.cents),0) remaining_cents, coalesce(sum(a.fee_cents),0) refunded_fee_cents,
                coalesce(sum(a.fee_tax_cents),0) refunded_tax_cents FROM invoice_collections c
                LEFT JOIN invoice_adjustments a ON a.collection_id=c.id WHERE c.entity_id=? AND c.location_id=?
                GROUP BY c.id ORDER BY c.id DESC""",
                (eid,user().location))]
        return {"refundable": [row for row in rows if row["remaining_cents"] > 0] if user().allows("refund_collection") else [],
                "can_write_off": user().allows("write_off") and invoice["selling_location_id"] == user().location}

    @app.post("/api/collections/{eid}/adjustments")
    async def adjust_invoice(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            body = await data(request)
            kind, key, reason = body.get("kind"), body.get("request_key"), body.get("reason")
            if kind not in ("refund", "write_off") or not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", key):
                raise ValueError("Choose an adjustment type and reference.")
            if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
                raise ValueError("Enter a reason for this adjustment.")
            amount = financials.cents(order_pricing.amount(body.get("amount"), "Adjustment amount"))
            if not amount:
                raise ValueError("Enter a positive adjustment amount.")
            u = user()
            collection_id = body.get("collection_id") if kind == "refund" else None
            if kind == "refund" and type(collection_id) is not int:
                raise ValueError("Choose the payment being refunded.")
            permission = "refund_collection" if kind == "refund" else "write_off"
            if not u.allows(permission):
                return error("This role cannot post that adjustment.", 403)
            with closing(pos.get_rw()) as con, con:
                con.execute("BEGIN IMMEDIATE")
                if kind == "refund":
                    current = staff.session(con, request.cookies.get(pos.COOKIE))
                    if (not current or current.must_change_password or not current.allows("refund_collection")
                            or (current.id,current.location,current.register) != (u.id,u.location,u.register)):
                        return error("Refund permission or register changed. Reload the POS.", 403)
                    u = current
                previous = con.execute("SELECT * FROM invoice_adjustments WHERE request_key=?", (key,)).fetchone()
                if previous:
                    fields = ("entity_id","collection_id","location_id","register_id","staff_id","kind","cents","reason")
                    if tuple(previous[field] for field in fields) != (eid,collection_id,u.location,u.register,u.id,kind,amount,reason.strip()):
                        return error("This adjustment reference is already in use.", 409)
                    if previous["fee_cents"] or previous["fee_tax_cents"]:
                        if body.get("expected_refund_cents") != amount + previous["fee_cents"] + previous["fee_tax_cents"]:
                            return error("This adjustment reference is already in use.", 409)
                    return {"ok":True,"id":previous["id"],"replayed":True}
                invoice = pos.receivables.Receivables(con, financials.OrderLedger(con)).invoice(eid)
                if pos.order_removal.pending(con,eid):
                    return error('Complete or cancel the pending removal before adjusting the invoice.',409)
                if not invoice or invoice["open_balance"] is None:
                    return error("Verify the invoice balance before adjusting it.", 409)
                fee_refund = tax_refund = 0
                if kind == "write_off":
                    if invoice["selling_location_id"] != u.location:
                        return error("Switch to the selling location to write off this invoice.", 403)
                    if amount > invoice["open_balance"]:
                        return error("Write-off exceeds the open balance.", 409)
                else:
                    if u.register is None:
                        return error("Select a register to record the refund.")
                    payment = con.execute("SELECT * FROM invoice_collections WHERE id=? AND entity_id=? AND location_id=?",
                                          (collection_id,eid,u.location)).fetchone()
                    if not payment:
                        return error("Choose a collection at this location.", 404)
                    if gateway_checkout.linked_payment(con,payment["payment_id"]):
                        return error("Use the administrator verified processor refund on the original order.",409)
                    refunded, refunded_fee, refunded_tax = con.execute("""SELECT coalesce(sum(cents),0),
                        coalesce(sum(fee_cents),0),coalesce(sum(fee_tax_cents),0) FROM invoice_adjustments WHERE collection_id=?""",
                        (collection_id,)).fetchone()
                    try:
                        fee_refund, tax_refund = order_refunds.collection_fees(payment, amount, refunded, refunded_fee, refunded_tax)
                    except ValueError as exc:
                        return error(str(exc), 409)
                    if payment["account_request_key"] and payment["fee_cents"] and body.get("expected_refund_cents") != amount + fee_refund + tax_refund:
                        return error("Review the refund amount, including its card fee and tax.", 409)
                    if pos.collection_limit_exceeded(con, u, collection_id, amount):
                        return error("This refund exceeds the store limit. Ask an administrator.", 403)
                adjustment = con.execute("""INSERT INTO invoice_adjustments
                    (request_key,entity_id,collection_id,location_id,register_id,staff_id,kind,cents,reason,posted_at,fee_cents,fee_tax_cents)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (key,eid,collection_id,u.location,u.register,u.id,kind,amount,reason.strip(),pos.now_iso(),fee_refund,tax_refund)).lastrowid
                if kind == "refund":
                    order_refunds.restore_collection_credit(pos,con,eid,adjustment,amount)
                audit(con, "orders", eid, kind, None, json.dumps({"id":adjustment,"cents":amount,"reason":reason.strip(),
                      "fee_cents":fee_refund,"fee_tax_cents":tax_refund}))
        except (ValueError,pos.DecimalException) as exc:
            return error(str(exc))
        return {"ok":True,"id":adjustment}

    @app.post("/api/collections/receipt/{collection_id}")
    async def collection_receipt(collection_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(send_collection_receipt, pos, collection_id)

    @app.get('/api/collections/receipt/{collection_id}/paid-invoices')
    async def collection_paid_invoice_options(collection_id: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        def load():
            with closing(pos.get_db()) as con, con:
                con.execute('BEGIN')
                return paid_collection_invoices(pos, con, collection_id, user())
        return await run_in_threadpool(load)

    @app.post('/api/collections/receipt/{collection_id}/paid-invoices/{operation}')
    async def collection_paid_invoice_email(collection_id: int, operation: str, request: Request):
        if denied := await pos.guard(request):
            return denied
        body = await data(request)
        def process():
            if operation not in ('preview', 'send'):
                return error('Choose an email operation.', 404)
            with closing(pos.get_db()) as con, con:
                con.execute('BEGIN')
                options = paid_collection_invoices(pos, con, collection_id, user())
            if isinstance(options, Response):
                return options
            scope = {key:options[key] for key in ('account_key', 'invoice_ids')}
            scope['document'] = 'paid_invoices'
            if (not options['invoice_ids'] or any(body.get(key) != value for key,value in scope.items())
                    or set(body) - set(scope) - {'recipient_email','digest','request_key'}):
                return error('The paid invoices changed. Review the payment copies again.', 409)
            return pos.statement_email.process(pos, user().id, body, send=operation == 'send')
        return await run_in_threadpool(process)

    @app.get("/api/collections")
    async def branch_collections(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            start, end = financials.date_bounds(request.query_params)
        except ValueError as exc:
            return error(str(exc))
        location = pos.branch_id()
        with closing(pos.get_db()) as con:
            rows = [row for row in collection_activity(con, location)
                    if financials.within(row["business_date"], start, end)]
            types = payment_types.configured(con)
            for row in rows:
                choice = types.get(row["method"])
                row["method_label"] = choice["name"] if choice else payment_types.identity(row["method"])[1]
        total_fee = sum(row["fee_cents"] for row in rows)
        total_fee_tax = sum(row["fee_tax_cents"] for row in rows)
        total = sum(row["cents"] for row in rows if row["method"] != "store_credit")
        return {**financials.page_rows(rows, request.query_params), "total_amount": (total + total_fee + total_fee_tax) / 100,
                "fee_amount": total_fee / 100, "fee_tax_amount": total_fee_tax / 100}



def collection_activity(con, location):
    records = con.execute("""SELECT c.id,c.entity_id,o.increment_id,c.location_id,c.cents,c.method,c.collected_at,c.register_id,
        c.fee_cents,c.fee_tax_cents,'Account collection' AS activity,c.check_number
        FROM invoice_collections c JOIN orders o USING(entity_id) WHERE (? IS NULL OR c.location_id=?)
        UNION ALL
        SELECT NULL,p.entity_id,o.increment_id,coalesce(p.collection_location_id,1),
            CAST(round(p.amount*100) AS INTEGER),p.method,coalesce(p.paid_at,o.created_at),p.register_id,0,0,'Checkout payment',p.check_number
        FROM payments p JOIN orders o USING(entity_id)
        WHERE p.source='clone' AND p.amount>0
          AND (? IS NULL OR coalesce(p.collection_location_id,1)=?)
        UNION ALL
        SELECT NULL,a.entity_id,o.increment_id,a.location_id,-a.cents,c.method,a.posted_at,a.register_id,
            -a.fee_cents,-a.fee_tax_cents,'Account refund',c.check_number
        FROM invoice_adjustments a JOIN invoice_collections c ON c.id=a.collection_id JOIN orders o ON o.entity_id=a.entity_id
        WHERE a.kind='refund' AND (? IS NULL OR a.location_id=?)
        UNION ALL
        SELECT NULL,p.entity_id,o.increment_id,r.location_id,-r.cents,p.method,r.posted_at,r.register_id,0,0,'Checkout refund',p.check_number
        FROM checkout_refunds r JOIN payments p ON p.id=r.payment_id JOIN orders o ON o.entity_id=p.entity_id
        WHERE (? IS NULL OR r.location_id=?)
        ORDER BY collected_at DESC""", (location,) * 8)
    rows = [{**dict(record), "business_date": financials.date_text(record["collected_at"], utc=True)} for record in records]
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='store_credit_entries'").fetchone():
        rows.extend({"id":None,"entity_id":row["entity_id"],"increment_id":row["reference"],"location_id":row["location_id"],
            "cents":row["cents"],"method":row["method"],"collected_at":row["posted_at"],"register_id":row["register_id"],
            "fee_cents":0,"fee_tax_cents":0,"activity":"Store credit issued","check_number":row["check_number"],
            "business_date":financials.date_text(row["posted_at"],utc=True)}
            for row in con.execute("SELECT * FROM store_credit_entries WHERE cents>0 AND method<>'store_credit' AND (? IS NULL OR location_id=?)",(location,location)))
    return sorted(rows, key=lambda row:row["collected_at"] or "", reverse=True)


def collection_receipt_record(con, collection_id, u):
    row = con.execute("""SELECT c.*,o.increment_id,r.status,o.status AS order_status,o.detail_status AS order_detail_status,a.response
        FROM invoice_collections c
        JOIN orders o USING(entity_id) JOIN collection_receipts r ON r.collection_id=c.id
        LEFT JOIN account_collection_requests a ON a.request_key=c.account_request_key
        WHERE c.id=? AND c.location_id=? AND c.staff_id=? AND c.register_id=?""", (collection_id,u.location,u.id,u.register)).fetchone()
    if not row or (row["status"] != "sent" and financials.is_cancelled(row["order_status"], row["order_detail_status"])):
        return error("Collection receipt not found.", 404)
    return row


def cash_receipt_values(con, row):
    if __package__:
        from . import cash_tender
    else:
        import cash_tender
    return cash_tender.read(con, 'payments', row['payment_id'])


def collection_receipt_order(con, row):
    account_payment = json.loads(row["response"]) if row["response"] else None
    if account_payment and con.execute("SELECT count(*) FROM invoice_collections WHERE account_request_key=?",
                                       (row["account_request_key"],)).fetchone()[0] != len(account_payment["allocations"]):
        return error("An invoice for this payment has been removed.", 409)
    amount = (account_payment["total_cents"] if account_payment else row["cents"]) / 100
    card = card_display.event_label(con, f"collection:{row['id']}")
    return {"increment_id": row["increment_id"], "items": [], "created_at": row["collected_at"],
             "card_labels": [card] if card else [],
             "account_payment": account_payment, "collection_id": row["id"],
             "store_credit_issued": (account_payment.get("store_credit_cents", 0) if account_payment else con.execute("SELECT coalesce(sum(cents),0) FROM store_credit_entries WHERE source_key=?", (f"invoice:{row['id']}",)).fetchone()[0]) / 100,
             "payment_method": row["method"], "payment_method_print": payment_types.label(con, row["method"]),
             "check_number": row["check_number"],
             **cash_receipt_values(con, row),
             "financial": {"kind": "Account payment", "invoice_total": amount, "paid": amount,
                           "tax": None, "refund": None, "due": None,
                           "business_date": financials.date_text(row["collected_at"], utc=True)}}


def send_collection_receipt(pos, collection_id):
    u = staff.CURRENT.get()
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        row = collection_receipt_record(con, collection_id, u)
        if isinstance(row, Response):
            return row
        if row["status"] == "sent":
            return {"ok": True, "already_sent": True}
        if row["status"] != "pending":
            return error("Check the printer. This receipt may already have been sent.", 409)
        settings = pos.read_settings(con, location=u.location, register=u.register)
        try:
            printer = receipt_printing.configuration(settings)
        except ValueError as exc:
            return error(str(exc))
        if printer.mode == "disabled":
            return error("Enable a printer at the collecting location.", 409)
        order = collection_receipt_order(con, row)
        if isinstance(order, Response):
            return order
        payload = receipt_printing.format_receipt(printer, settings, order, cash_drawer=row["method"] == "cash")
        con.execute("UPDATE collection_receipts SET status='sending' WHERE collection_id=?", (collection_id,))
    result, state = {"ok": True}, "sent"
    try:
        receipt_printing.send(printer, payload)
    except receipt_printing.PrinterError as exc:
        result, state = error(str(exc), 502), "uncertain" if exc.uncertain else "pending"
    with closing(pos.get_rw()) as con, con:
        con.execute("UPDATE collection_receipts SET status=? WHERE collection_id=?", (state, collection_id))
    return result


def collection_tax_days(con, rows, start, end, location):
    by_day = {row["business_date"]: row for row in rows}
    records = con.execute("""SELECT c.collected_at AS posted, c.fee_tax_cents AS amount, o.status, o.detail_status
        FROM invoice_collections c JOIN orders o USING (entity_id)
        WHERE c.fee_tax_cents>0 AND (? IS NULL OR coalesce(o.selling_location_id,1)=?)
        UNION ALL SELECT a.posted_at, -a.fee_tax_cents, o.status, o.detail_status
        FROM invoice_adjustments a JOIN orders o USING (entity_id)
        WHERE a.fee_tax_cents>0 AND (? IS NULL OR coalesce(o.selling_location_id,1)=?)""", (location,location,location,location))
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='request_payments'").fetchone():
        from itertools import chain
        records = chain(records, con.execute("""SELECT p.posted,p.tax AS amount
            FROM request_payments p JOIN payment_requests r ON r.id=p.request_id
            WHERE p.posted IS NOT NULL AND p.tax>0 AND r.target LIKE 'proposal:%'
            AND (? IS NULL OR r.location=?)""", (location,location)))
    for record in records:
        day = financials.date_text(record["posted"], utc=True)
        if not day or not financials.within(day, start, end):
            continue
        row = by_day.setdefault(day, {"business_date": day, "invoices": 0, "tax": 0, "missing_tax": 0})
        row["collection_fee_tax"] = row.get("collection_fee_tax", 0) + record["amount"]
    return sorted(by_day.values(), key=lambda row: row["business_date"])


def paid_collection_invoices(pos, con, collection_id, operator):
    row = collection_receipt_record(con, collection_id, operator)
    if isinstance(row, Response):
        return row
    ids = [record[0] for record in con.execute('SELECT entity_id FROM invoice_collections WHERE account_request_key=? ORDER BY id',
        (row['account_request_key'],))] if row['account_request_key'] else [row['entity_id']]
    report = receivables.Receivables(con, financials.OrderLedger(con))
    key = report.accounts.order_accounts.get(row['entity_id'])
    if not key:
        return {'account_key':None, 'invoice_ids':[], 'invoices':[]}
    documents = pos.account_documents.AccountDocuments(report, key, set(ids))
    invoices = [{'entity_id':eid, **paid} for eid in ids if (paid := documents.paid_invoice(eid))]
    return {'account_key':key, 'invoice_ids':[invoice['entity_id'] for invoice in invoices], 'invoices':invoices,
            'name':documents.profile.get('name') or 'Customer'}
