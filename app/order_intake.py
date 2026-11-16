"""Order taker preferences and in-store pickup scheduling."""

from datetime import date, time
import re

if __package__:
    from . import financials, staff
else:
    import financials
    import staff


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS order_taker_preferences (
        administrator INTEGER NOT NULL REFERENCES staff_accounts(id),
        location INTEGER NOT NULL REFERENCES locations(id),
        employee INTEGER NOT NULL REFERENCES staff_accounts(id),
        PRIMARY KEY(administrator, location)
    )""")


def taker_choices(con, user):
    sales_roles = sorted(role for role, permissions in staff.ROLE_PERMISSIONS.items() if "sell" in permissions)
    slots = ",".join("?" for _ in sales_roles)
    employees = [dict(row) for row in con.execute(f"""SELECT a.id,a.name FROM staff_accounts a
        WHERE a.active AND (a.company_role IN ('owner','admin') OR EXISTS (
            SELECT 1 FROM staff_locations s WHERE s.staff_id=a.id AND s.location_id=? AND s.grant_name IN ({slots})
        )) ORDER BY a.name COLLATE NOCASE,a.id""", (user.location, *sales_roles))]
    saved = con.execute("SELECT employee FROM order_taker_preferences WHERE administrator=? AND location=?",
                        (user.id, user.location)).fetchone()
    selected = saved[0] if saved and any(row["id"] == saved[0] for row in employees) else None
    return {"employees": employees, "selected_id": selected}


def selected_taker(choices, employee_id):
    if type(employee_id) is int:
        for employee in choices["employees"]:
            if employee["id"] == employee_id:
                return employee
    raise ValueError("Choose an active employee who can take orders at this location.")


def save_taker(con, user, employee_id):
    choices = taker_choices(con, user)
    selected_taker(choices, employee_id)
    con.execute("""INSERT INTO order_taker_preferences(administrator,location,employee) VALUES(?,?,?)
        ON CONFLICT(administrator,location) DO UPDATE SET employee=excluded.employee""",
                (user.id, user.location, employee_id))
    return choices["selected_id"]


def is_pickup(order):
    return (bool(re.search(r"\bpick[\s-]*up\b", str(order.get("order_type") or ""), re.IGNORECASE))
            or str(order.get("channel_suffix") or "").strip().casefold().split("-")[0] == "pu")


def validate_pickup(day, clock):
    try:
        if date.fromisoformat(day).isoformat() != day or not re.fullmatch(r"[0-9]{2}:[0-9]{2}", clock):
            raise ValueError
        time.fromisoformat(clock)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid pickup date and time.") from None


def pickup_schedule(order):
    day = financials.date_text(order.get("delivery_date")) or financials.date_text(order.get("delivery_date_disp"))
    clock = order.get("pickup_time")
    if not clock:
        # Archived delivery dates can carry a time. Midnight was used for date-only captures.
        match = re.match(r"^\d{4}-\d{2}-\d{2}[T ](\d{2}:\d{2})", order.get("delivery_date") or "")
        if match and match[1] != "00:00":
            clock = match[1]
    try:
        local_time = time.fromisoformat(clock).strftime("%I:%M %p").lstrip("0")
    except (TypeError, ValueError):
        local_time = None
    if not day and not local_time:
        return "Date and time pending"
    return f"{day or 'Date not recorded'} · {local_time or 'Time not recorded'}"
