"""Atomic setup for the clock. Existing staff keep their identity and POS grants."""
import sqlite3

if __package__:
    from . import payroll, staff, timeclock as tc, timeclock_api as clock
else:
    import payroll
    import staff
    import timeclock as tc
    import timeclock_api as clock


def remove(db, actor, worker, dedicated, now):
    person = clock.profile(db, worker)
    if clock.open_card(db, worker):
        raise tc.TimeError("Finish the open shift before removing this employee.", 409)
    db.execute("DELETE FROM time_challenges WHERE worker=?", (worker,))
    db.execute("DELETE FROM time_app_credentials WHERE worker=?", (worker,))
    db.execute("UPDATE time_profiles SET enabled=0 WHERE worker=?", (worker,))
    archived = True
    if dedicated:
        db.execute("DELETE FROM staff_sessions WHERE staff_id=?", (worker,))
        db.execute("UPDATE staff_accounts SET active=0 WHERE id=?", (worker,))
        # A zero-hour employee can appear in a saved payroll without a single punch.
        used = db.execute("""SELECT 1 FROM time_cards WHERE worker=?
            UNION ALL SELECT 1 FROM time_corrections WHERE worker=?
            UNION ALL SELECT 1 FROM payroll_lines WHERE worker=?
            UNION ALL SELECT 1 FROM time_history WHERE actor=?
            UNION ALL SELECT 1 FROM payroll_runs r, json_each(r.snapshot,'$.workers') w
                      WHERE json_extract(w.value,'$.worker')=? LIMIT 1""", (worker,) * 5).fetchone()
        if not used:
            db.execute("SAVEPOINT unused_clock")
            try:
                for table in ("time_profile_terms", "time_jobs", "time_rates", "payroll_workers", "time_profiles"):
                    db.execute(f"DELETE FROM {table} WHERE worker=?", (worker,))
                db.execute("DELETE FROM staff_locations WHERE staff_id=?", (worker,))
                db.execute("DELETE FROM staff_accounts WHERE id=?", (worker,))
                archived = False
            except sqlite3.IntegrityError:
                # A reference outside timekeeping also requires retaining this identity.
                db.execute("ROLLBACK TO unused_clock")
            db.execute("RELEASE unused_clock")
    else:
        db.execute("DELETE FROM staff_locations WHERE staff_id=? AND grant_name='time_self'", (worker,))
    tc.history(db, actor, "clock_archived" if archived else "clock_deleted", now, before=person)
    return {"worker": worker, "archived": archived}


def manage(pos, user, operation, data, now):
    if not user.admin:
        raise tc.TimeError("Timeclock administration is required.", 403)
    creating = data.get("worker") is None and operation == "employee"
    worker = None if creating else tc.integer(data.get("worker"), "employee")
    password = data.get("password")
    if creating or password:
        if not isinstance(password, str) or not password.strip() or not 8 <= len(password) <= 256:
            raise tc.TimeError("Use 8–256 characters for the Timeclock password.")
    encoded = staff.PASSWORDS.hash(password) if password else None
    with clock.transaction(pos) as db:
        existing = tc.row(db, "SELECT id,active,company_role FROM staff_accounts WHERE id=?", (worker,))
        if not creating and not existing:
            raise tc.TimeError("Employee not found.", 404)
        if existing and existing["company_role"] in ("owner", "admin") and (
                worker != user.id and user.company_role != "owner"):
            raise tc.TimeError("Only the owner can manage another administrator.", 403)
        grants = {row[0] for row in db.execute("SELECT grant_name FROM staff_locations WHERE staff_id=?", (worker,))}
        dedicated = creating or (not existing["company_role"] and grants == {"timeclock_only"})
        if operation == "remove_employee":
            return remove(db, user.id, worker, dedicated, now)
        locations = data.get("locations")
        if not isinstance(locations, list) or not locations or not all(type(x) is int for x in locations):
            raise tc.TimeError("Choose at least one timeclock location.")
        locations = set(locations)
        available = {row[0] for row in db.execute("SELECT id FROM locations WHERE active=1")}
        if not locations <= available:
            raise tc.TimeError("Choose active locations.")
        running = clock.open_card(db, worker)
        if running and running["location"] not in locations:
            raise tc.TimeError("Finish the open shift before removing its location.", 409)
        if dedicated:
            try:
                username, name = staff.validate_identity(data.get("username"), data.get("name"))
            except ValueError as exc:
                raise tc.TimeError(str(exc)) from exc
            if staff.login_identifier_taken(db, username, worker):
                raise tc.TimeError("That username is already taken. Link existing staff instead.", 409)
            if creating:
                worker = db.execute("""INSERT INTO staff_accounts(username,name,password_hash)
                                       VALUES(?,?,?)""", (username, name, encoded)).lastrowid
            else:
                if not existing["active"] and not encoded:
                    raise tc.TimeError("Set a new password to reactivate this timeclock login.")
                db.execute("""UPDATE staff_accounts SET name=?, username=?, active=1,
                              password_hash=coalesce(?,password_hash) WHERE id=?""", (name, username, encoded, worker))
                if encoded:
                    db.execute("DELETE FROM staff_sessions WHERE staff_id=?", (worker,))
        elif not existing["active"]:
            raise tc.TimeError("Activate the linked staff account in Employees & locations first.", 409)
        if encoded:
            db.execute("INSERT OR REPLACE INTO time_app_credentials(worker,password_hash) VALUES(?,?)",
                       (worker, encoded))
        db.execute("DELETE FROM time_challenges WHERE worker=?", (worker,))
        role = "timeclock_only" if dedicated else "time_self"
        db.execute("DELETE FROM staff_locations WHERE staff_id=? AND grant_name=?", (worker, role))
        db.executemany("INSERT INTO staff_locations VALUES(?,?,?)", [(worker, loc, role) for loc in sorted(locations)])
        current = clock.profile(db, worker) if db.execute(
            "SELECT 1 FROM time_profiles WHERE worker=?", (worker,)).fetchone() else {}
        schedule = tc.get_schedule(db, tc.integer(data.get("schedule"), "pay schedule"))
        clock.save_profile(db, {"worker": worker, "relationship": current.get("relationship", "employee"),
                                "basis": current.get("basis", "hourly"), "schedule": schedule["id"],
                                "enabled": True}, user.id, now)
        if data.get("amount") not in (None, ""):
            if current.get("basis", "hourly") != "hourly":
                raise tc.TimeError("Use advanced pay settings for non-hourly rates.")
            clock.save_rate(db, {"worker": worker, "starts": data.get("starts"), "unit": "hour",
                                 "amount": data["amount"], "supersede": True}, user.id, now)
        if "overtime_eligible" in data:
            item = tc.row(db, "SELECT external_id FROM payroll_workers WHERE worker=?", (worker,))
            payroll.configuration(db, user, {"action": "worker", "worker": worker,
                "external_id": item["external_id"] if item else "", "overtime_eligible": data["overtime_eligible"]}, now)
        tc.history(db, user.id, "clock_created" if creating else "clock_updated", now,
                   after={"worker": worker, "locations": sorted(locations), "password_set": bool(encoded)})
        return {"worker": worker}
