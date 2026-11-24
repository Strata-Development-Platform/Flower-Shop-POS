"""Configured overdue charges, auditable waivers and account-statement notices."""
import asyncio
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal, DecimalException
import json
from hashlib import sha256
import secrets
import sqlite3

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import financials, order_numbers, order_pricing, receivables, staff
    from .request_payloads import json_object
else:
    import financials, order_numbers, order_pricing, receivables, staff
    from request_payloads import json_object

TYPE = 'House Account / Late Fee'
DEFAULTS = {'enabled': False, 'kind': 'fixed', 'value': '0', 'days_overdue': 1, 'repeat_days': 0, 'taxable': False}


SCHEMA = {
    "late_fee_policy": """CREATE TABLE IF NOT EXISTS late_fee_policy (
        id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, last_run_day TEXT)""",
    "late_fee_assessments": """CREATE TABLE IF NOT EXISTS late_fee_assessments (
        id INTEGER PRIMARY KEY, parent_entity_id INTEGER NOT NULL REFERENCES orders(entity_id),
        fee_entity_id INTEGER NOT NULL UNIQUE REFERENCES orders(entity_id), assessed_on TEXT NOT NULL,
        basis_cents INTEGER NOT NULL, fee_cents INTEGER NOT NULL, policy TEXT NOT NULL,
        waived_cents INTEGER NOT NULL DEFAULT 0, waived_at TEXT, waived_by INTEGER REFERENCES staff_accounts(id), reason TEXT,
        UNIQUE(parent_entity_id,assessed_on))""",
    "late_fee_import_waivers": """CREATE TABLE IF NOT EXISTS late_fee_import_waivers (
        customer_id INTEGER NOT NULL REFERENCES customers(customer_id), charge_date TEXT NOT NULL,
        cents INTEGER NOT NULL, removed_at TEXT NOT NULL, staff_id INTEGER NOT NULL REFERENCES staff_accounts(id),
        reason TEXT NOT NULL, PRIMARY KEY(customer_id,charge_date))""",
}


def migrate(db):
    for sql in SCHEMA.values():
        db.execute(sql)


def today():
    return datetime.now(financials.SHOP_TIME).date()


def policy(db):
    row = db.execute('SELECT config FROM late_fee_policy WHERE id=1').fetchone()
    return {**DEFAULTS, **(json.loads(row[0]) if row else {})}


def validate(body):
    if not isinstance(body, dict) or set(body) != set(DEFAULTS) or type(body['enabled']) is not bool or type(body['taxable']) is not bool:
        raise ValueError('Choose the late-fee rule, amount and timing.')
    if body['kind'] not in ('fixed', 'percentage'):
        raise ValueError('Choose a fixed amount or percentage.')
    value = (order_pricing.rate(body['value'], 'Late fee percentage') if body['kind'] == 'percentage'
             else order_pricing.amount(body['value'], 'Late fee amount'))
    if body['enabled'] and value <= 0:
        raise ValueError('Enter a positive late fee before enabling it.')
    for key, minimum, maximum in (('days_overdue', 1, 3650), ('repeat_days', 0, 3650)):
        if type(body[key]) is not int or not minimum <= body[key] <= maximum:
            raise ValueError('Use whole days: at least 1 day overdue; repeat 0 for once, or a positive interval.')
    return {**body, 'value': format(value, 'f')}


def create_charge(pos, db, invoice, profile, amount, basis, config, day):
    numbers = order_numbers.advance_sequences(db)
    eid, reference = numbers['entity_id'], f"{numbers['increment_id']}-LF-HA"
    stamp = pos.now_iso()
    amount = Decimal(amount) / 100
    rate = order_pricing.rate(pos.read_settings(db, location=invoice['selling_location_id']).get('tax_rate', pos.CHECKOUT_SETTINGS['tax_rate'][0]), 'Tax rate') if config['taxable'] else Decimal('0')
    tax = order_pricing.cents(amount * rate / 100)
    total = amount + tax
    values = {'entity_id': eid, 'increment_id': reference, 'channel_suffix': 'LF-HA', 'source': 'clone',
              'status': 'processing', 'detail_status': 'Late fee', 'created_at': stamp, 'updated_at': stamp,
              'order_date_disp': day, 'order_type': TYPE, 'currency': 'USD',
              'customer_id': profile.get('customer_id'), 'customer_name': profile.get('name'),
              'customer_email': profile.get('email'), 'guest_email_key': financials.buyer_email(profile.get('email')),
              'billing_name': profile.get('name'), 'billing_addr_raw': pos.customer_address(profile),
              'house_account_due_date': day, 'payment_method': 'house_account', 'payment_method_print': 'House Account',
              'subtotal': float(amount), 'tax': float(tax), 'report_tax_rate': str(rate), 'grand_total': float(total), 'base_grand_total': float(total),
              'total_paid': 0, 'selling_location_id': invoice['selling_location_id'],
              'fulfillment_location_id': invoice['selling_location_id'], 'ticket_printed': 'No'}
    db.execute(pos.INSERT_ORDER_SQL, [values.get(key) for key in pos.ORDER_COLS])
    db.execute('''INSERT INTO order_items(entity_id,line_no,name,category,qty,price,subtotal,tax,row_total,source)
        VALUES(?,1,?,'Late fees',1,?,?,?,?,'clone')''',
               (eid, 'Late fee for invoice ' + str(invoice['increment_id']), float(amount), float(amount), float(tax), float(total)))
    db.execute('''INSERT INTO late_fee_assessments(parent_entity_id,fee_entity_id,assessed_on,basis_cents,fee_cents,policy)
        VALUES(?,?,?,?,?,?)''', (invoice['entity_id'], eid, day, basis, financials.cents(total), json.dumps(config, sort_keys=True)))
    pos.audit(db, 'orders', eid, 'late_fee_assessed', None,
              json.dumps({'invoice': invoice['entity_id'], 'basis_cents': basis, 'amount': str(total), 'policy': config}), actor='late-fee-system')
    pos.save_version(db, eid, 'late-fee-system', 'late-fee')
    db.execute("UPDATE seq SET next=next+1 WHERE name IN ('entity_id','increment_id')")


def assess(pos, *, as_of=None, force=False):
    day = as_of or today()
    with closing(pos.get_rw()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        config = policy(db)
        if not config['enabled']:
            return 0
        previous = db.execute('SELECT last_run_day FROM late_fee_policy WHERE id=1').fetchone()
        if not force and previous and previous[0] == day.isoformat():
            return 0
        report = receivables.Receivables(db, financials.OrderLedger(db))
        fees = {row['fee_entity_id'] for row in db.execute('SELECT fee_entity_id FROM late_fee_assessments')}
        last = dict(db.execute('SELECT parent_entity_id,max(assessed_on) FROM late_fee_assessments GROUP BY parent_entity_id'))
        invoices = [report.invoice(eid) for eid in report.ledger.entries if eid not in fees and report.raw_orders[eid].get('order_type') != TYPE]
        invoices = [row for row in invoices if row and not row.get('removal_pending') and row['open_balance'] is not None and row['account_key']]
        credits = defaultdict(int)
        for row in invoices:
            if row['open_balance'] < 0:
                credits[row['account_key']] -= row['open_balance']
        created = 0
        for invoice in sorted(invoices, key=lambda row: (row['business_date'] or '', row['entity_id'])):
            amount = invoice['open_balance']
            if amount <= 0:
                continue
            due = financials.date_text(invoice.get('house_account_due_date'))
            if not due and invoice['business_date']:
                due = financials.net_30_due_date(invoice['business_date'])
            if not due or date.fromisoformat(due) >= day or day < date.fromisoformat(due) + timedelta(days=config['days_overdue']):
                continue
            key, eid = invoice['account_key'], invoice['entity_id']
            covered = min(amount, credits[key])
            credits[key] -= covered
            basis = amount - covered
            if not basis:
                continue
            if eid in last and (not config['repeat_days'] or day < date.fromisoformat(last[eid]) + timedelta(days=config['repeat_days'])):
                continue
            if day.isoformat() < config.get('effective_from', day.isoformat()):
                continue
            value = Decimal(config['value'])
            cents = financials.cents(value) if config['kind'] == 'fixed' else int((Decimal(basis) * value / 100).quantize(Decimal('1'), rounding='ROUND_HALF_UP'))
            if cents:
                create_charge(pos, db, invoice, report.accounts.profiles[key], cents, basis, config, day.isoformat())
                created += 1
        db.execute('UPDATE late_fee_policy SET last_run_day=? WHERE id=1', (day.isoformat(),))
        return created


async def run(pos):
    while True:
        try:
            await run_in_threadpool(assess, pos)
        except (sqlite3.Error, ValueError, KeyError):
            pos.LOGGER.warning('Late-fee assessment could not complete; it will retry.')
        await asyncio.sleep(60)


def fee_rows(db, *, account_key=None, include_closed=False, query=''):
    report = receivables.Receivables(db, financials.OrderLedger(db))
    if account_key and account_key.startswith('customer:') and account_key[9:].isdecimal():
        cid = int(account_key[9:])
        account_key = 'customer:' + str(report.accounts.aliases.get(cid, cid))
    rows = []
    people = dict(db.execute('SELECT id,name FROM staff_accounts'))
    for row in db.execute('SELECT * FROM late_fee_assessments ORDER BY assessed_on DESC,id DESC'):
        invoice = report.invoice(row['fee_entity_id'])
        key = report.accounts.order_accounts.get(row['fee_entity_id'])
        profile = report.accounts.profiles.get(key, {})
        remaining = invoice['open_balance'] if invoice and invoice['open_balance'] is not None else 0
        rows.append({'id': 'native:' + str(row['fee_entity_id']), 'account_key': key, 'name': profile.get('name') or 'Unknown account',
                     'date': row['assessed_on'], 'amount_cents': row['fee_cents'], 'remaining_cents': max(remaining, 0),
                     'invoice_id': row['parent_entity_id'], 'fee_invoice_id': row['fee_entity_id'],
                     'status': 'Outstanding' if remaining > 0 else 'Removed' if row['waived_at'] or invoice and invoice['written_off'] else 'Paid / closed',
                     'reason': row['reason'], 'removed_by': people.get(row['waived_by']), 'source': 'POS',
                     'invoice_reference': report.raw_orders.get(row['parent_entity_id'], {}).get('increment_id')})
    waivers = {(row['customer_id'], row['charge_date']): row for row in db.execute('SELECT * FROM late_fee_import_waivers')}
    _, imported = receivables.late_fee_snapshot(db)
    for cid, charged, amount in imported:
        key = 'customer:' + str(report.accounts.aliases.get(cid, cid))
        waiver = waivers.get((cid, charged))
        remaining = max(amount - (waiver['cents'] if waiver else 0), 0)
        rows.append({'id': f'imported:{cid}:{charged}', 'account_key': key, 'name': report.accounts.profiles.get(key, {}).get('name') or 'Unknown account',
                     'date': charged, 'amount_cents': amount, 'remaining_cents': remaining, 'invoice_id': None,
                     'fee_invoice_id': None, 'status': 'Outstanding' if remaining else 'Removed',
                     'reason': waiver['reason'] if waiver else None, 'removed_by': people.get(waiver['staff_id']) if waiver else None, 'source': 'Imported', 'invoice_reference': None})
    query = query.strip().casefold()
    return [row for row in rows if (not account_key or row['account_key'] == account_key)
            and (include_closed or row['remaining_cents'] > 0)
            and (not query or query in (row['name'] + ' ' + row['id']).casefold())]


def fee_digest(rows):
    return sha256(json.dumps(sorted((row['id'], row['account_key'], row['remaining_cents'])
                                   for row in rows if row['remaining_cents'] > 0)).encode()).hexdigest()


def remove(pos, body):
    ids, all_fees = body.get('ids'), body.get('all_outstanding') is True
    reason = body.get('reason')
    if (not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or
            not all_fees and (not isinstance(ids, list) or not ids or not all(isinstance(key, str) for key in ids))):
        raise ValueError('Select late fees and enter a removal reason.')
    if all_fees and 'ids' in body:
        raise ValueError('Choose selected fees or all outstanding fees.')
    if set(body) - {'ids', 'all_outstanding', 'reason', 'account_key', 'q', 'digest'} or not isinstance(body.get('q') or '', str):
        raise ValueError('Choose supported late-fee removal fields.')
    account = body.get('account_key') or None
    if account is not None and not isinstance(account, str):
        raise ValueError('Choose a customer account.')
    with closing(pos.get_rw()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        rows = fee_rows(db, account_key=account, query=body.get('q') or '')
        if all_fees and body.get('digest') != fee_digest(rows):
            raise ValueError('The outstanding fees changed. Refresh and review the bulk removal again.')
        if not all_fees:
            rows = [row for row in rows if row['id'] in set(ids)]
            if len(rows) != len(set(ids)):
                raise ValueError('Some selected fees changed. Refresh the list before removing them.')
        actor, stamp = staff.CURRENT.get(), pos.now_iso()
        for row in rows:
            amount = row['remaining_cents']
            if row['source'] == 'POS':
                invoice = db.execute('SELECT coalesce(selling_location_id,1) FROM orders WHERE entity_id=?', (row['fee_invoice_id'],)).fetchone()
                db.execute('''INSERT INTO invoice_adjustments(request_key,entity_id,location_id,staff_id,kind,cents,reason,posted_at)
                    VALUES(?,?,?,?,'write_off',?,?,?)''',
                           ('late-fee-' + secrets.token_hex(16), row['fee_invoice_id'], invoice[0], actor.id, amount, reason.strip(), stamp))
                db.execute('''UPDATE late_fee_assessments SET waived_cents=waived_cents+?,waived_at=?,waived_by=?,reason=?
                    WHERE fee_entity_id=?''', (amount, stamp, actor.id, reason.strip(), row['fee_invoice_id']))
            else:
                _, cid, charged = row['id'].split(':')
                db.execute('''INSERT INTO late_fee_import_waivers(customer_id,charge_date,cents,removed_at,staff_id,reason)
                    VALUES(?,?,?,?,?,?) ON CONFLICT(customer_id,charge_date) DO UPDATE SET cents=cents+excluded.cents,
                    removed_at=excluded.removed_at,staff_id=excluded.staff_id,reason=excluded.reason''',
                           (int(cid), charged, amount, stamp, actor.id, reason.strip()))
            pos.audit(db, 'late_fees', row['id'], 'removed', str(amount), json.dumps({'reason': reason.strip(), 'account_key': row['account_key']}))
        return {'removed': len(rows), 'amount': sum(row['remaining_cents'] for row in rows) / 100}


def install(pos):
    @pos.app.get('/api/accounting/late-fees')
    async def late_fee_list(request: Request):
        if denied := await pos.guard(request):
            return denied
        p = request.query_params
        with closing(pos.get_db()) as db:
            db.execute('BEGIN')
            rows = fee_rows(db, account_key=p.get('account_key'), include_closed=p.get('history') == '1', query=p.get('q') or '')
            active = [row for row in rows if row['remaining_cents'] > 0]
            page = financials.page_rows(rows, p)
            return {**page, 'outstanding_count': len(active), 'outstanding_amount': sum(row['remaining_cents'] for row in active) / 100,
                    'digest': fee_digest(active), 'account_keys': sorted({row['account_key'] for row in active if row['account_key']}), 'policy': policy(db)}

    @pos.app.post('/api/accounting/late-fees/policy')
    async def late_fee_policy_save(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            config = validate(await json_object(request))
            with closing(pos.get_rw()) as db, db:
                before = policy(db)
                config['effective_from'] = before.get('effective_from', today().isoformat()) if before['enabled'] else today().isoformat()
                db.execute('''INSERT INTO late_fee_policy(id,config,last_run_day) VALUES(1,?,NULL)
                    ON CONFLICT(id) DO UPDATE SET config=excluded.config,last_run_day=NULL''', (json.dumps(config),))
                pos.audit(db, 'late_fee_policy', 1, 'updated', json.dumps(before), json.dumps(config))
            assessed = await run_in_threadpool(assess, pos, force=True)
            return {'policy': config, 'assessed': assessed}
        except (ValueError, TypeError, DecimalException) as exc:
            return JSONResponse({'error': str(exc)}, 400)

    @pos.app.post('/api/accounting/late-fees/assess')
    async def late_fee_assess(request: Request):
        if denied := await pos.guard(request):
            return denied
        return {'assessed': await run_in_threadpool(assess, pos, force=True)}

    @pos.app.post('/api/accounting/late-fees/remove')
    async def late_fee_remove(request: Request):
        if denied := await pos.guard(request):
            return denied
        try:
            return await run_in_threadpool(remove, pos, await json_object(request))
        except (ValueError, TypeError) as exc:
            return JSONResponse({'error': str(exc)}, 400)
