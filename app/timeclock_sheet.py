"""Worker-scoped timesheet calendar, hours, and earnings estimates."""

from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from html import escape

if __package__:
    from . import timeclock as tc, timeclock_grid
else:
    import timeclock as tc
    import timeclock_grid


SALARY_PERIODS = {"weekly": 52, "biweekly": 26, "semimonthly": 24, "monthly": 12}
RATE_LABELS = {"hour": "per hour", "period": "per pay period", "annual": "per year", "job": "per job"}


def timecards(db, worker, start, end, schedule=None):
    return tc.rows(db, """SELECT c.*, c.id IN (SELECT card FROM time_history WHERE action='corrected' AND card IS NOT NULL) AS corrected,
        l.name AS location_name FROM time_cards c JOIN locations l ON l.id=c.location
        WHERE c.worker=? AND c.started<? AND (c.ended IS NULL OR c.ended>?) AND (? IS NULL OR c.schedule=?)
        ORDER BY c.started,c.id""", (worker, end, start, schedule, schedule))


def periods_for_week(db, schedule, first, last):
    periods = {row["start_day"]: row for row in tc.previews(schedule, first.isoformat(), 0)
               if row["start_day"] <= last.isoformat()}
    periods.update((row["start_day"], row) for row in tc.rows(db, """
        SELECT start_day,end_day,pay_day FROM time_periods WHERE schedule=? AND start_day<=? AND end_day>=?
        ORDER BY start_day""", (schedule["id"], last.isoformat(), first.isoformat())))
    return [periods[key] for key in sorted(periods)]


def period_summary(db, p, schedule, period, now, location):
    start, end = tc.period_times(period, schedule)
    rates = tc.rows(db, "SELECT * FROM time_rates WHERE worker=? ORDER BY id", (p["worker"],))
    totals = {"worked": 0, "paid": 0, "paid_break": 0, "unpaid_break": 0}
    rate_lines = {}
    earnings, missing = Decimal(0), False
    basis = p["basis"]
    basis_changed = False
    for card in timecards(db, p["worker"], start, min(end, now), schedule["id"]):
        breaks = tc.card_breaks(db, card["id"])
        for day, _, _, a, b, paid_break, unpaid_break in tc.segments(
                {**card, "ended": card["ended"] or now}, breaks, schedule, start, min(end, now)):
            paid = b - a - unpaid_break
            totals["paid"] += paid
            totals["worked"] += paid - paid_break
            totals["paid_break"] += paid_break
            totals["unpaid_break"] += unpaid_break
            if not paid:
                continue
            basis_changed |= card["basis"] != basis
            rate = tc.rate_at(rates, card, day, schedule["currency"])
            if rate:
                rate_lines[rate["id"]] = rate
                if rate["unit"] == "hour":
                    earnings += Decimal(rate["amount"]) * paid / 3600
            else:
                missing = True

    default_scope = {"basis": basis, "location": location, "job": ""}
    base = tc.rate_at(rates, default_scope, period["start_day"], schedule["currency"])
    if not rate_lines and base:
        rate_lines[base["id"]] = base
    note = None
    if basis_changed:
        note = "Pay basis changed during the period. Review the rates before estimating earnings."
    elif basis == "flat":
        note = "Flat job fees depend on job completion. Review the applicable rates."
    elif basis == "salary":
        final = tc.rate_at(rates, default_scope, period["end_day"], schedule["currency"])
        if not base or base != final or any(rate != base for rate in rate_lines.values()):
            note = "A single salary rate could not be determined for this period."
        elif base["unit"] == "period":
            earnings = Decimal(base["amount"])
        elif divisor := SALARY_PERIODS.get(schedule["frequency"]):
            earnings = Decimal(base["amount"]) / divisor
        else:
            note = "Set a per-period salary rate for this custom pay schedule."
    elif missing or not rate_lines:
        note = "A pay rate is missing for this period."
    return {
        **period, **totals, "currency": schedule["currency"],
        "rates": [{key: rate[key] for key in ("amount", "unit", "currency")} for rate in rate_lines.values()],
        "earnings": None if note else str(earnings.quantize(Decimal(".01"), ROUND_HALF_UP)),
        "earnings_note": note,
    }


def print_sheet(data, period_cards=None):
    def fmt(value, zone):
        return tc.local_time(value, zone).strftime("%b %d, %Y %I:%M %p %Z") if value is not None else "Open"

    def hours(seconds):
        return f"{seconds / 3600:.2f} h"

    period = data["pay_period"]
    weekly = data["week"]
    start, end = ((period["start_day"], period["end_day"]) if period_cards is not None
                  else (weekly["start_day"], weekly["end_day"]))
    cards = data["cards"] if period_cards is None else period_cards
    rows = "".join(('<tr class="sheet-corrected">' if card.get("corrected") else "<tr>") + "".join(f"<td>{escape(str(value))}</td>" for value in (
        card["location_name"] + (" · Corrected" if card.get("corrected") else ""), fmt(card["visible_start"], card["display_zone"]), fmt(card["visible_end"], card["display_zone"]),
        hours(card["worked"]), hours(card["paid_break"]), hours(card["unpaid_break"]), hours(card["paid"]),
    )) + "</tr>" for card in cards) or '<tr><td colspan="7">No shifts recorded for this range.</td></tr>'
    rates = ", ".join(f'{rate["currency"]} {rate["amount"]} {RATE_LABELS[rate["unit"]]}'
                     for rate in (period["rates"] if period else ())) or "Unavailable"
    earnings = (f'{period["currency"]} {period["earnings"]}' if period and period["earnings"] is not None
                else (period["earnings_note"] if period else "No pay period available"))
    title = "Pay period timesheet" if period_cards is not None else "Weekly timesheet"
    cutoff = (f'<p>Workweek ends {escape(fmt(weekly["cutoff"], data["zone"]))}</p>'
              if period_cards is None and weekly["cutoff"] else "")
    return f"""<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
    <style>@page {{margin:13mm}} body {{font:14px system-ui,sans-serif;color:#172824;margin:1.5rem}}
    h1 {{margin-bottom:.2rem}} dt {{font-weight:bold}} dd {{margin:0 0 .6rem}}
    table {{border-collapse:collapse;width:100%;margin:1rem 0}} th,td {{padding:.45rem;text-align:left;border-bottom:1px solid #b8c5c1}}
    tr {{break-inside:avoid}} thead {{display:table-header-group}}
    @media print {{body {{margin:0}} button {{display:none}}}}
    {timeclock_grid.STYLE}</style>
    <main><h1>{title}</h1><p>{escape(data['worker'])} · {escape(start)} through {escape(end)}</p>
    {cutoff}
    <button type="button" onclick="window.print()">Print or save as PDF</button>
    <dl><dt>Weekly paid hours</dt><dd>{timeclock_grid.employee_duration(weekly['paid'])}</dd>
    <dt>Weekly hours worked</dt><dd>{timeclock_grid.employee_duration(weekly['worked'])}</dd>
    <dt>Selected pay period paid hours{f" · {escape(period['start_day'])} – {escape(period['end_day'])}" if period else ''}</dt><dd>{hours(period['paid']) if period else 'Unavailable'}</dd>
    <dt>Pay rate</dt><dd>{escape(rates)}</dd><dt>Estimated gross earnings for the pay period</dt>
    <dd>{escape(earnings)}</dd></dl>
    {data.get('comparison_html', '') if period_cards is None else ''}
    {timeclock_grid.printable_grid(data.get('weekly_grid', '')) if period_cards is None else ''}
    <table><thead><tr><th>Location</th><th>Start</th><th>End</th><th>Worked</th><th>Paid break</th>
    <th>Unpaid break</th><th>Paid hours</th></tr></thead><tbody>{rows}</tbody></table></main></html>"""
