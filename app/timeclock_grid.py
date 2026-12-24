"""Civil-day timesheet grids. Payroll continues to use the configured workday rules."""
from datetime import timedelta
from collections import defaultdict
from html import escape

if __package__:
    from . import timeclock as tc
else:
    import timeclock as tc

STYLE = """
.timesheet-scroll{overflow-x:auto;margin:1rem 0}.timesheet-grid{border-collapse:separate;border-spacing:0;width:100%;min-width:1050px;table-layout:fixed}
.timesheet-grid caption{text-align:left;font-weight:700;padding:.6rem 0}.timesheet-grid th,.timesheet-grid td{border:1px solid #c6d4ce;padding:.6rem;vertical-align:top;text-align:left;overflow-wrap:anywhere}
.timesheet-grid th{background:#edf5f1;color:#183d2f}.timesheet-grid .sheet-person{width:140px}.sheet-shift{border-left:4px solid #258064;background:#f0f7f4;color:#183d2f;padding:.5rem;margin:.3rem 0 .7rem;border-radius:4px;font-size:.85rem}
.sheet-shift p{margin:.25rem 0}.sheet-bar{display:flex;height:10px;border:1px solid #647f73;border-radius:3px;overflow:hidden;margin:.5rem 0}.sheet-work{background:#258064}.sheet-paid{background:#d9a52a}.sheet-unpaid{background:#a36bbc}
.sheet-break{border-left:3px solid #d9a52a;padding-left:.35rem}.sheet-break.unpaid{border-color:#a36bbc}.sheet-muted{font-size:.8rem;color:#52675d}.sheet-open{font-weight:700}.sheet-legend{display:flex;gap:1rem;flex-wrap:wrap;font-size:.9rem}.sheet-legend span:before{content:'';display:inline-block;width:.8rem;height:.8rem;margin-right:.3rem;background:#258064}.sheet-legend .paid:before{background:#d9a52a}.sheet-legend .unpaid:before{background:#a36bbc}

.sheet-shift.sheet-corrected,.sheet-corrected,.sheet-corrected td,.sheet-corrected summary{color:#a01320;background:#fff3f3;border-color:#b31c29}
.sheet-shift summary{cursor:pointer;font-weight:600}
.sheet-shift .sheet-edit{padding:.25rem .45rem;font-size:.82rem;min-height:0}
.timesheet-grid .sheet-total{background:#eff6f2;font-variant-numeric:tabular-nums}
.timesheet-grid .sheet-period{width:145px}
.sheet-period-item+.sheet-period-item{border-top:1px solid #abc1b6;margin-top:.55rem;padding-top:.55rem}
.sheet-period-item small,.sheet-period-item strong{display:block}
.sheet-period-end{border-left:3px solid #257253;padding-left:.4rem}
@media screen{
.timesheet-grid th[scope=row],.timesheet-grid .sheet-person{position:sticky;left:0;z-index:1}
.timesheet-grid td,.timesheet-grid th{padding:.42rem}
}
@media screen and (max-width:720px){
.timesheet-grid,.timesheet-grid tbody,.timesheet-grid tr,.timesheet-grid caption{display:block;min-width:0;width:auto}
.timesheet-grid thead{position:absolute;clip-path:inset(50%);width:1px;height:1px;overflow:hidden}
.timesheet-grid th[scope=row]{display:block;position:static}
.timesheet-grid td[data-label]{display:grid;grid-template-columns:6.2rem minmax(0,1fr);align-items:start;gap:.3rem}
.timesheet-grid td[data-label]::before{content:attr(data-label);grid-column:1;grid-row:1;font-weight:600}
.timesheet-grid td[data-label]>*{grid-column:2}
.timesheet-grid tr{margin-bottom:1rem}
}
@media print{.sheet-edit{display:none}.timesheet-grid .sheet-period{width:14%}.sheet-corrected{print-color-adjust:exact}}
@media print{.timesheet-scroll{overflow:visible}.timesheet-grid{min-width:0;font-size:8pt}.timesheet-grid th,.timesheet-grid td{padding:.25rem}.timesheet-grid .sheet-person{width:12%}.sheet-shift{font-size:8pt;padding:.25rem;break-inside:avoid}.sheet-bar{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""


def duration_label(seconds):
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds_part = divmod(rest, 60)
    clock = f'{hours}:{minutes:02d}' + (f':{seconds_part:02d}' if seconds_part else '')
    return f'{clock} ({seconds / 3600:.2f} h)'


def grids(cards, first, last, zone, now, start, end, workers=()):
    """Clip visual slices to actual instants, including DST, overnight and open shifts."""
    first, last = tc.day(first), tc.day(last)
    people = {item['worker']: item['name'] for item in workers}
    people.update((c['worker'], c.get('name', people.get(c['worker'], 'Worker'))) for c in cards)
    by_worker = defaultdict(list)
    for card in cards:
        by_worker[card['worker']].append(card)
    result = []
    cursor = first
    while cursor <= last:
        days = []
        for offset in range(min(7, (last - cursor).days + 1)):
            day = cursor + timedelta(days=offset)
            a, b = tc.midnight(day, zone), tc.midnight(day + timedelta(days=1), zone)
            days.append({'date': day.isoformat(), 'label': day.strftime('%a %b %d'), 'start': a, 'end': b})
        rows = []
        for worker, name in sorted(people.items(), key=lambda pair: (pair[1].casefold(), pair[0])):
            cells = []
            for day in days:
                shifts = []
                for card in by_worker[worker]:
                    finish = card['ended'] if card['ended'] is not None else now
                    a, b = max(card['started'], day['start'], start), min(finish, day['end'], end, now)
                    if b <= a:
                        continue
                    breaks = []
                    for pause in card['breaks']:
                        x, y = max(pause['started'], a), min(pause['ended'] if pause['ended'] is not None else now, b)
                        if y > x:
                            breaks.append({'kind': pause['kind'], 'start': x, 'end': y,
                                           'open': pause['ended'] is None and y == now,
                                           'continued': x != pause['started'], 'continues': y != (pause['ended'] or now)})
                    breaks.sort(key=lambda item: item['start'])
                    pieces, point = [], a
                    for pause in breaks:
                        if pause['start'] > point:
                            pieces.append({'kind': 'work', 'seconds': pause['start'] - point})
                        pieces.append({'kind': pause['kind'], 'seconds': pause['end'] - pause['start']})
                        point = max(point, pause['end'])
                    if point < b:
                        pieces.append({'kind': 'work', 'seconds': b - point})
                    unpaid = sum(p['end'] - p['start'] for p in breaks if p['kind'] == 'unpaid')
                    shifts.append({'id': card['id'], 'corrected': bool(card.get('corrected')), 'location': card['location_name'], 'start': a, 'end': b,
                                   'continued': a != card['started'], 'continues': b != finish,
                                   'open': card['ended'] is None and b == now, 'breaks': breaks, 'pieces': pieces,
                                   'worked': sum(piece['seconds'] for piece in pieces if piece['kind'] == 'work'),
                                   'paid': b - a - unpaid, 'elapsed': b - a})
                cells.append({'shifts': sorted(shifts, key=lambda shift: shift['start']),
                              'worked': sum(s['worked'] for s in shifts),
                              'paid': sum(s['paid'] for s in shifts)})
            rows.append({'worker': worker, 'name': name, 'cells': cells,
                         'worked': sum(c['worked'] for c in cells), 'paid': sum(c['paid'] for c in cells)})
        result.append({'first': days[0]['date'], 'last': days[-1]['date'], 'days': days, 'rows': rows, 'zone': zone})
        cursor += timedelta(days=7)
    return result


def printable_grid(html):
    return html.replace("<details>", "<details open>")


def period_cell(summary, week):
    parts = []
    for period in summary["pay_periods"]:
        end = period["end_day"]
        ending = week["first"] <= end <= week["last"]
        label = "Period ends " + end if ending else "Through " + end
        style = "sheet-period-item sheet-period-end" if ending else "sheet-period-item"
        parts.append(f'<div class="{style}"><small>{escape(period["schedule_name"])} · {period["start_day"]}</small>'
                     f'<small>{label}</small><strong>{duration_label(period["paid"])}</strong></div>')
    for name in summary["missing_schedules"]:
        parts.append(f'<small>No period set for {escape(name)}</small>')
    return '<td class="sheet-total" data-label="Pay period">' + (''.join(parts) or 'No period set') + '</td>'


def employee_duration(seconds, *, stacked=False):
    """Round each display independently from the recorded seconds."""
    hours, minutes = divmod((seconds + 30) // 60, 60)
    hundredths = (seconds + 18) // 36
    decimal = f"{hundredths / 100:.2f} h"
    duration = f"{hours}h {minutes:02d}m"
    if stacked:
        return f"<strong>{decimal}</strong><small>{duration}</small>"
    return f"{decimal} ({duration})"


def employee_totals(values):
    return "".join(
        f'<div class="sheet-period-item"><small>{key.title()}</small>'
        f'{employee_duration(values[key], stacked=True)}</div>'
        for key in ("worked", "paid")
    )


def render(weeks, totals=None, *, edit=False, employee=False):
    summaries = {item["worker"]: item for item in totals or ()}
    e = lambda value: escape(str(value))
    hours = duration_label
    html = '<div class="sheet-legend" aria-label="Timesheet legend"><span>Working</span><span class="paid">Paid break</span><span class="unpaid">Unpaid break</span><b class="sheet-corrected">Corrected</b></div>'
    for week in weeks:
        clock = lambda seconds: tc.local_time(seconds, week['zone']).strftime('%I:%M %p %Z').lstrip('0')
        rows = ''
        for row in week['rows']:
            cells = ''
            for day, cell in zip(week['days'], row['cells']):
                shifts = ''
                for s in cell['shifts']:
                    left = 'Continued at' if s['continued'] else 'Clock in'
                    right = 'On clock as of' if s['open'] else 'Continues after' if s['continues'] else 'Clock out'
                    bars = ''.join(f'<span class="sheet-{p["kind"]}" style="width:{p["seconds"] / s["elapsed"] * 100:.4f}%"></span>' for p in s['pieces'])
                    breaks = ''.join(f'<p class="sheet-break {e(p["kind"])}">{e(p["kind"].capitalize())} break: {e(clock(p["start"]))} – {e(clock(p["end"]))}{" (open)" if p["open"] else " (continued)" if p["continued"] or p["continues"] else ""}</p>' for p in s['breaks'])
                    style = "sheet-shift sheet-corrected" if s["corrected"] else "sheet-shift"
                    marker = " · Corrected" if s["corrected"] else ""
                    button = (f'<button type="button" class="secondary sheet-edit" data-time-edit="{s["id"]}">Correct</button>'
                              if edit and len(cell["shifts"]) > 1 else "")
                    finish = "Open" if s["open"] else clock(s["end"])
                    worked = f'<p>{employee_duration(s["worked"])} worked</p>' if employee else ""
                    shifts += (
                        f'<article class="{style}"><details>'
                        f'<summary>{e(clock(s["start"]))} – {e(finish)}{marker}</summary>'
                        f'<strong>{e(s["location"])}</strong><p>{left} {e(clock(s["start"]))}</p>'
                        f'<p class="{"sheet-open" if s["open"] else ""}">{right} {e(clock(s["end"]))}</p>'
                        f'<div class="sheet-bar" aria-hidden="true">{bars}</div>{breaks}'
                        f'{worked}<p>{hours(s["paid"])} paid</p></details>{button}</article>'
                    )
                total = f'<strong>{cell["paid"] / 3600:.2f} h</strong>' if shifts else '<span class="sheet-muted">—</span>'
                if employee and shifts:
                    total = employee_totals(cell)
                if edit and len(cell["shifts"]) == 1:
                    shift_id = cell["shifts"][0]["id"]
                    total = (f'<button type="button" class="secondary sheet-edit" data-time-edit="{shift_id}" '
                             f'aria-label="Edit {e(row["name"])} on {e(day["label"])}">Edit · {cell["paid"] / 3600:.2f} h</button>')
                if edit:
                    caption = "Add shift" if shifts else "Add time"
                    total += (f'<button type="button" class="secondary sheet-edit" data-time-day="{e(day["date"])}" '
                              f'data-worker="{e(row["worker"])}" aria-label="{caption} for {e(row["name"])} '
                              f'on {e(day["label"])}">{caption}</button>')
                editable_cell = ' data-time-cell' if edit else ''
                cells += f'<td data-label="{e(day["label"])}"{editable_cell}>{total}{shifts}</td>'
            week_total = f'<strong>{hours(row["paid"])}</strong>'
            if employee:
                week_total = employee_totals(row)
            cells += f'<td class="sheet-total" data-label="Week">{week_total}</td>'
            if totals is not None:
                cells += period_cell(summaries.get(row["worker"], dict(pay_periods=[], missing_schedules=[])), week)
            rows += f'<tr><th scope="row">{e(row["name"])}</th>{cells}</tr>'
        headings = ''.join(f'<th scope="col"><time datetime="{day["date"]}">{e(day["label"])}</time></th>' for day in week['days'])
        headings += '<th scope="col">Week totals</th>' if employee else '<th scope="col">Week paid</th>'
        if totals is not None:
            headings += '<th scope="col" class="sheet-period">Pay period paid</th>'
        empty = f'<tr><td colspan="{len(week["days"]) + 2 + int(totals is not None)}">No time recorded for this range.</td></tr>'
        html += f'<div class="timesheet-scroll" tabindex="0" role="region" aria-label="Weekly timesheet {week["first"]}"><table class="timesheet-grid"><caption>{week["first"]} – {week["last"]} · {e(week["zone"])}</caption><thead><tr><th scope="col" class="sheet-person">Worker</th>{headings}</tr></thead><tbody>{rows or empty}</tbody></table></div>'
    return html + '<p class="sheet-muted">Select a shift for breaks and location. Clock times use the time zone shown above. Shifts crossing midnight are continued in the next day. Grid totals cover calendar days in this range; payroll uses the configured workday and pay-period rules. Open shifts and breaks run through the last refresh.</p>'
