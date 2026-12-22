"""Read-only calendar-week and full-pay-period totals for timeclock comparisons."""
from datetime import timedelta
from html import escape

if __package__:
    from . import timeclock as tc, timeclock_grid
else:
    import timeclock as tc
    import timeclock_grid

TOTAL_KEYS = ('worked', 'paid', 'paid_break', 'unpaid_break')


def monday(day):
    return day - timedelta(days=day.weekday())


def week_links(first, today):
    """Calendar dates keep a week seven local days wide across clock changes."""
    previous, following = first - timedelta(days=7), first + timedelta(days=7)
    return {"previous": previous.isoformat() if previous.year >= 1900 else None,
            "next": following.isoformat() if following <= today else None,
            "current": monday(today).isoformat()}


def cards_in(db, worker, start, end, locations=None, schedule=None):
    params = [worker, end, start]
    scope = ''
    if locations is not None:
        if not locations:
            return []
        scope += ' AND location IN (' + ','.join('?' for _ in locations) + ')'
        params.extend(sorted(locations))
    if schedule is not None:
        scope += ' AND schedule=?'
        params.append(schedule)
    return tc.rows(db, '''SELECT * FROM time_cards WHERE worker=? AND started<?
        AND (ended IS NULL OR ended>?)''' + scope + ' ORDER BY started,id', tuple(params))


def total(db, cards, start, end, now):
    result = dict.fromkeys(TOTAL_KEYS, 0)
    for card in cards:
        a = max(start, card['started'])
        b = min(end, card['ended'] if card['ended'] is not None else now, now)
        if b <= a:
            continue
        pauses = tc.card_breaks(db, card['id'])
        paid_break = tc.seconds_in_breaks(pauses, a, b, 'paid')
        unpaid_break = tc.seconds_in_breaks(pauses, a, b, 'unpaid')
        result['worked'] += b - a - paid_break - unpaid_break
        result['paid'] += b - a - unpaid_break
        result['paid_break'] += paid_break
        result['unpaid_break'] += unpaid_break
    return result


def summaries(db, workers, first, last, zone, now, *, locations=None, schedule=None):
    """Count all punches in scope, without loading pay rates or other workers' data."""
    first, last = tc.day(first), tc.day(last)
    start, end = tc.midnight(first, zone), tc.midnight(last + timedelta(days=1), zone)
    result = []
    for worker in workers:
        wid = worker['worker']
        week_cards = cards_in(db, wid, start, end, locations, schedule)
        terms = tc.rows(db, '''SELECT schedule,effective FROM time_profile_terms
            WHERE worker=? AND effective<? ORDER BY effective''', (wid, end))
        earlier = [item for item in terms if item['effective'] <= start]
        baseline = tc.row(db, 'SELECT schedule FROM time_profiles WHERE worker=?', (wid,))
        candidates = {earlier[-1]['schedule'] if earlier else baseline['schedule']}
        candidates.update(item['schedule'] for item in terms if item['effective'] > start)
        candidates.update(card['schedule'] for card in week_cards)
        if schedule is not None:
            candidates = {schedule}
        periods, missing = [], []
        for sid in sorted(candidates):
            sched = tc.get_schedule(db, sid)
            local_first = tc.local_time(start, sched['zone']).date()
            local_last = tc.local_time(end - 1, sched['zone']).date()
            # Saved dates take precedence over generated dates. Generating a preview
            # never creates or changes a payroll period.
            saved = tc.rows(db, f'''SELECT id,start_day,end_day,pay_day,{tc.PERIOD_LOCKED} AS locked FROM time_periods p
                WHERE schedule=? AND start_day<=? AND end_day>=? ORDER BY start_day''',
                (sid, local_last.isoformat(), local_first.isoformat()))
            selected = {(p['start_day'], p['end_day']): p for p in saved}
            day = local_first
            while day <= local_last:
                if not any(p['start_day'] <= day.isoformat() <= p['end_day'] for p in saved):
                    preview = tc.previews(sched, day.isoformat(), now)
                    if preview:
                        p = preview[0]
                        selected.setdefault((p['start_day'], p['end_day']), p)
                day += timedelta(days=1)
            if not selected:
                missing.append(sched['name'])
            for p in sorted(selected.values(), key=lambda item: item['start_day']):
                a, b = tc.period_times(p, sched)
                if a >= end or b <= start:
                    continue
                cards = cards_in(db, wid, a, b, locations, sid)
                periods.append({**p, 'schedule': sid, 'schedule_name': sched['name'], 'zone': sched['zone'],
                                **total(db, cards, a, b, now)})
        result.append({'worker': wid, 'name': worker['name'],
                       'week': total(db, week_cards, start, end, now),
                       'pay_periods': periods, 'missing_schedules': missing})
    return result


def render(rows, first, last, *, scoped=False):
    e = lambda value: escape(str(value))
    duration = timeclock_grid.duration_label
    body = ''
    for row in rows:
        periods = ''.join(f'<div class="time-period-total"><strong>{e(p["schedule_name"])}</strong>'
                          f'<div>{e(p["start_day"])} – {e(p["end_day"])} · {e(p["zone"])}</div>'
                          f'<strong>{duration(p["paid"])} paid</strong></div>' for p in row['pay_periods'])
        if row['missing_schedules']:
            periods += '<p>No pay period configured for this week: ' + e(', '.join(row['missing_schedules'])) + '</p>'
        body += f'<tr><th scope="row">{e(row["name"])}</th><td><strong>{duration(row["week"]["paid"])}</strong></td>'
        body += ''.join(f'<td>{duration(row["week"][key])}</td>' for key in ('worked', 'paid_break', 'unpaid_break'))
        body += f'<td>{periods or "No pay period configured for this week."}</td></tr>'
    note = ('Totals include only the selected authorized locations and pay schedule. ' if scoped else '')
    return f'''<section class="time-comparison"><h3>Week and pay-period totals</h3>
    <p>{e(first)} – {e(last)} · Monday–Sunday</p><div class="timeclock-table"><table class="grid">
    <thead><tr><th scope="col">Worker</th><th scope="col">Week paid time</th><th scope="col">Week worked</th>
    <th scope="col">Paid breaks</th><th scope="col">Unpaid breaks</th><th scope="col">Full pay-period paid time</th></tr></thead>
    <tbody>{body or '<tr><td colspan="6">No workers match this selection.</td></tr>'}</tbody></table></div>
    <p class="sub">Hours:minutes(:seconds), with decimal hours in parentheses. No punch rounding is added. {note}
    Pay-period totals include time outside the displayed week and run through the last refresh. When a week crosses a pay-period boundary, each full period is listed separately. Payroll workweek and overtime rules retain their configured boundaries.</p></section>'''


def printable(data):
    e = lambda value: escape(str(value))
    location = next((loc['name'] for loc in data['locations'] if loc['id'] == data['location']), 'All authorized locations')
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>Weekly timesheet comparison</title>
    <style>@page{{size:landscape;margin:10mm}}body{{font:14px system-ui,sans-serif;color:#183d2f;margin:1rem}}
    table{{width:100%;border-collapse:collapse}}th,td{{border:1px solid #b8c5c1;padding:.5rem;text-align:left;vertical-align:top}}
    .time-period-total+.time-period-total{{border-top:1px solid #b8c5c1;margin-top:.5rem;padding-top:.5rem}}
    thead{{display:table-header-group}}tr{{break-inside:avoid}}.sub{{font-size:.9em}}
    {timeclock_grid.STYLE}@media print{{button{{display:none}}body{{margin:0}}}}</style></head><body><main>
    <h1>Weekly timesheet comparison</h1><p>{e(data['from'])} – {e(data['through'])} · Monday–Sunday · {e(data['zone'])} · {e(location)}</p>
    <button type="button" onclick="window.print()">Print or save as PDF</button>
    {timeclock_grid.printable_grid(data['weekly_grid'])}{data['comparison_html']}</main></body></html>'''
