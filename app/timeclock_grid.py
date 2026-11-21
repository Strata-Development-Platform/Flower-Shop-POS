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
                    shifts.append({'id': card['id'], 'location': card['location_name'], 'start': a, 'end': b,
                                   'continued': a != card['started'], 'continues': b != finish,
                                   'open': card['ended'] is None and b == now, 'breaks': breaks, 'pieces': pieces,
                                   'paid': b - a - unpaid, 'elapsed': b - a})
                cells.append({'shifts': sorted(shifts, key=lambda shift: shift['start']),
                              'paid': sum(s['paid'] for s in shifts)})
            rows.append({'worker': worker, 'name': name, 'cells': cells, 'paid': sum(c['paid'] for c in cells)})
        result.append({'first': days[0]['date'], 'last': days[-1]['date'], 'days': days, 'rows': rows, 'zone': zone})
        cursor += timedelta(days=7)
    return result


def render(weeks):
    e = lambda value: escape(str(value))
    hours = duration_label
    html = '<div class="sheet-legend" aria-label="Timesheet legend"><span>Working</span><span class="paid">Paid break</span><span class="unpaid">Unpaid break</span></div>'
    for week in weeks:
        clock = lambda seconds: tc.local_time(seconds, week['zone']).strftime('%I:%M %p %Z').lstrip('0')
        rows = ''
        for row in week['rows']:
            cells = ''
            for cell in row['cells']:
                shifts = ''
                for s in cell['shifts']:
                    left = 'Continued at' if s['continued'] else 'Clock in'
                    right = 'On clock as of' if s['open'] else 'Continues after' if s['continues'] else 'Clock out'
                    bars = ''.join(f'<span class="sheet-{p["kind"]}" style="width:{p["seconds"] / s["elapsed"] * 100:.4f}%"></span>' for p in s['pieces'])
                    breaks = ''.join(f'<p class="sheet-break {e(p["kind"])}">{e(p["kind"].capitalize())} break: {e(clock(p["start"]))} – {e(clock(p["end"]))}{" (open)" if p["open"] else " (continued)" if p["continued"] or p["continues"] else ""}</p>' for p in s['breaks'])
                    shifts += f'<article class="sheet-shift"><strong>{e(s["location"])}</strong><p>{left} {e(clock(s["start"]))}</p><p class="{"sheet-open" if s["open"] else ""}">{right} {e(clock(s["end"]))}</p><div class="sheet-bar" aria-hidden="true">{bars}</div>{breaks}<p>{hours(s["paid"])} paid</p></article>'
                total = f'<p class="sheet-muted">Day total {hours(cell["paid"])} paid</p>' if shifts else ''
                cells += f'<td>{shifts or "<span class=\"sheet-muted\">No time recorded</span>"}{total}</td>'
            rows += f'<tr><th scope="row">{e(row["name"])}<div class="sheet-muted">{hours(row["paid"])} paid</div></th>{cells}</tr>'
        headings = ''.join(f'<th scope="col"><time datetime="{day["date"]}">{e(day["label"])}</time></th>' for day in week['days'])
        empty = f'<tr><td colspan="{len(week["days"]) + 1}">No time recorded for this range.</td></tr>'
        html += f'<div class="timesheet-scroll" tabindex="0" role="region" aria-label="Weekly timesheet {week["first"]}"><table class="timesheet-grid"><caption>{week["first"]} – {week["last"]} · {e(week["zone"])}</caption><thead><tr><th scope="col" class="sheet-person">Worker / paid time</th>{headings}</tr></thead><tbody>{rows or empty}</tbody></table></div>'
    return html + '<p class="sheet-muted">Clock times use the time zone shown above. Shifts crossing midnight are continued in the next day. Grid totals cover calendar days in this range; payroll uses the configured workday and pay-period rules. Open shifts and breaks run through the last refresh.</p>'
