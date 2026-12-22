"""Transcribe paper amounts and use shared checkout for ledger writes."""
from contextlib import closing
from datetime import date, datetime, time, timezone
import json
import re
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import customer_accounts, customer_updates, financials, order_intake, order_pricing, payment_types, retail_register, staff
    from .request_payloads import json_object
else:
    import customer_accounts, customer_updates, financials, order_intake, order_pricing, payment_types, retail_register, staff
    from request_payloads import json_object

SCHEMA = """CREATE TABLE IF NOT EXISTS quick_ticket_entries (
    entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
    location_id INTEGER NOT NULL REFERENCES locations(id),
    paper_number TEXT COLLATE NOCASE,
    recipient_id INTEGER REFERENCES customers(customer_id),
    order_day TEXT NOT NULL, payment_day TEXT, payment_state TEXT NOT NULL,
    entered_at TEXT NOT NULL,
    UNIQUE(location_id,paper_number)
)"""
FIELDS = ('name', 'street', 'city', 'state', 'zip', 'phone', 'email', 'country', 'company')


def text(value, label, maximum=254):
    if value is None:
        return ''
    if not isinstance(value, str) or len(value) > maximum or '\0' in value:
        raise ValueError(f'Enter valid {label}.')
    return value.strip()


def day(value, label, today):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError:
        raise ValueError(f'Enter a valid {label}.') from None
    if value > today and label != 'pickup/delivery date':
        raise ValueError(f'{label.capitalize()} cannot be in the future.')
    return value


def profile(raw):
    if not isinstance(raw, dict):
        raise ValueError('Enter valid contact details.')
    result = {key: text(raw.get(key), key, 2000 if key == 'street' else 254) for key in FIELDS}
    cid = raw.get('customer_id')
    if cid is not None and (type(cid) is not int or cid <= 0):
        raise ValueError('Choose an existing customer or Create new.')
    return result, cid


def paper_amount(value, label):
    # A transcription must never silently round a handwritten amount.
    if not re.fullmatch(r"(?:[0-9]{1,10}(?:\.[0-9]{0,2})?|\.[0-9]{1,2})", str(value).strip()):
        raise ValueError(f"Enter {label} in dollars and cents, using 0 if none.")
    return order_pricing.amount(value, label)


def paper_price(raw, body, paid):
    p = order_pricing
    subtotal = paper_amount(raw.get("subtotal"), "subtotal")
    tax = paper_amount(raw.get("tax"), "tax")
    fee = paper_amount(raw.get("credit_fee"), "card fee")
    total = paper_amount(raw.get("total"), "total charged")
    delivery = paper_amount(body["delivery_charge"], "delivery charge")
    if body.get("charge_to_house_account") and not total:
        raise ValueError("A house-account charge requires a positive total.")
    # Unit prices, if supplied, are for item history only. They never set or
    # adjust any of the four paper totals. No tax rate or fee rate is inferred.
    lines = []
    for n, item in enumerate(body["items"], 1):
        qty = p.amount(item["qty"], "Quantity")
        price = paper_amount(item["price"], "unit price")
        discount = paper_amount(item["discount"], "item discount")
        extended = p.cents(qty * price)
        if discount > extended:
            raise ValueError("Item discount exceeds its price.")
        lines.append(p.LinePrice(n, qty, price, extended, discount, p.ZERO))
    return p.OrderPrice(lines=lines, subtotal=subtotal, discount=sum((x.discount for x in lines), p.ZERO),
        delivery=delivery, delivery_tax=p.ZERO, wire_fee=p.ZERO, tips=p.ZERO,
        credit_fee=fee, credit_fee_rate=p.ZERO, tax_rate=p.ZERO, tax=tax,
        before_credit_fee=total, total=total, payment_total=total if paid else None)


def prepare(pos, db, raw, *, strict=False):
    user = staff.CURRENT.get()
    zone = ZoneInfo(staff.location_time_zone(db, user.location))
    now = datetime.now(zone)
    today = now.date().isoformat()
    order_day = day(raw.get('order_date'), 'order date', today)
    fulfillment_day = day(raw.get('delivery_date'), 'pickup/delivery date', today)
    payment_state = raw.get('payment_state', 'unpaid')
    if payment_state not in ('paid', 'unpaid', 'house'):
        raise ValueError('Choose Paid, Unpaid/C.O.D. or House Account.')
    method = payment_types.tender_code(raw.get('method'))
    if (method == payment_types.HOUSE) != (payment_state == 'house'):
        raise ValueError('Choose House Account for a charge, or Cash, Credit or Check for other tickets.')
    if method == payment_types.SPLIT:
        if payment_state != 'unpaid':
            raise ValueError('Open an unpaid ticket to collect split payments.')
    elif method != payment_types.HOUSE:
        payment_types.validate_tender(db, method)
    settings = pos.read_settings(db, location=user.location)
    contacts = {}
    for role in ('sender', 'recipient'):
        fields, cid = profile(raw.get(role, {}))
        if cid:
            if not db.execute('SELECT 1 FROM customers WHERE customer_id=?', (cid,)).fetchone():
                raise ValueError('The selected contact no longer exists. Select it again.')
        contacts[role] = dict(fields=fields, customer_id=cid)
    sender, recipient = (contacts[role]['fields'] for role in ('sender', 'recipient'))
    sender_address = pos.customer_address(sender)
    if contacts['sender']['customer_id']:
        saved = customer_updates.profile(db, contacts['sender']['customer_id'])
        # A billing contact belongs on the sender copy, never in the delivery route.
        mailing = {**sender, 'attention': saved['attention']}
        if saved['billing_custom'] and all((saved.get(k) or '') == sender[k] for k in ('street', 'city', 'state', 'zip')):
            mailing.update(billing_custom=True, billing_raw=saved['billing_raw'])
        sender_address = pos.customer_address(mailing)
    adapted = {**raw, 'customer_id': contacts['sender']['customer_id'],
        'sender': {**sender, 'address': sender_address or ''},
        'recipient': {**recipient, 'address': pos.customer_address(recipient) or ''},
        'delivery_date': fulfillment_day,
        'delivery_fee_override': raw.get('fulfillment') == 'delivery',
        'delivery_route_quote': None}
    adapted['delivery_charge'] = raw.get('delivery_charge', '0')
    # Some paper slips have descriptions but no itemized pricing.
    unpriced = set()
    if isinstance(raw.get('items'), list):
        adapted['items'] = []
        for n, item in enumerate(raw['items'], 1):
            if isinstance(item, dict) and item.get('price') in ('', None):
                unpriced.add(n)
                item = {**item, 'price': '0'}
            adapted['items'].append(item)
    body = retail_register.order_body(adapted, settings, now)
    body['pickup_time'] = raw.get('pickup_time') if raw.get('fulfillment') == 'pickup' else None
    # Pickup recipient contact is optional and saved on the ordinary ticket.
    body.update(new_customer=None if contacts['sender']['customer_id'] else sender,
        match_sender_customer=True, customer_match_review=(raw.get('sender') or {}).get('match_token'),
        card_message=text(raw.get('card_message'), 'card message', 10000),
        occasion=text(raw.get('occasion'), 'occasion'), check_number=raw.get('check_number'),
        payment_method=method)
    if strict:
        for role in ('sender', 'recipient'):
            fields = contacts[role]['fields']
            if role == 'recipient' and raw.get('fulfillment') == 'pickup':
                continue
            for key in ('name', 'street', 'phone'):
                if not fields[key]:
                    raise ValueError(f'Enter the {"Charge To" if role == "sender" else "Send To"} {key}.')
        if not body['items']:
            raise ValueError('Add at least one description item.')
    if method == payment_types.HOUSE:
        body['charge_to_house_account'] = True
    payment_types.check_number(body.get('check_number'), method)
    priced = paper_price(raw, body, payment_state == 'paid')
    payment_day = None
    if payment_state == 'paid':
        body['payment'] = {'method': method, 'amount': str(priced.total)}
        payment_day = day(raw.get('payment_date') or order_day, 'payment date', today)
        if payment_day < order_day:
            raise ValueError('Payment date cannot precede the order date.')
        if strict and raw.get('payment_confirmed') is not True:
            raise ValueError('Confirm that payment was received before recording this paid ticket.')
        if method == 'cash':
            body['cash_received'] = raw.get('cash_received')
    paper_number = text(raw.get('paper_number'), 'paper ticket number', 80) or None
    entry = {'price': priced, 'unpriced': unpriced, 'order_day': order_day, 'payment_day': payment_day, 'paper_number': paper_number,
        'order_at': datetime.combine(date.fromisoformat(order_day), time(12), zone).astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
        'payment_at': datetime.combine(date.fromisoformat(payment_day), time(12), zone).astimezone(timezone.utc).isoformat() if payment_day else None,
        'paid': payment_state == 'paid', 'payment_state': payment_state, 'contacts': contacts,
        'raw_contacts': {role: raw.get(role, {}) for role in contacts}}
    for role, contact in contacts.items():
        update = entry['raw_contacts'][role].get('update')
        if update is not None:
            if not contact['customer_id'] or not isinstance(update, dict) or set(update) != {'expected_revision', 'fields'}:
                raise ValueError('Select the contact whose profile should be updated.')
            if customer_updates.clean(update['fields']) != contact['fields']:
                raise ValueError('Review the contact fields before updating its profile.')
    if entry['raw_contacts']['sender'].get('update'):
        body['customer_update'] = entry['raw_contacts']['sender']['update']
    # Include the paper evidence in the normal checkout fingerprint. HTTP retry
    # replays the original result before any new matching or duplicate checks.
    body['_quick_ticket'] = {key: raw.get(key) for key in ('order_date', 'payment_date', 'payment_state', 'payment_confirmed', 'paper_number', 'sender', 'recipient')}
    body['_quick_ticket']['amounts'] = {key: str(getattr(priced, key))
        for key in ('subtotal', 'delivery', 'tax', 'credit_fee', 'total')}
    body['_quick_ticket']['unpriced'] = sorted(unpriced)
    for key in ('expected_total', 'expected_payment_total', 'request_key'):
        if key in raw:
            body[key] = raw[key]
    return body, entry, priced, settings


def check_contacts(pos, db, entry):
    number = entry['paper_number']
    if number and db.execute('SELECT 1 FROM quick_ticket_entries WHERE location_id=? AND paper_number=?',
                              (staff.CURRENT.get().location, number)).fetchone():
        raise ValueError('This paper ticket number is already entered at this location. Open the existing ticket instead.')
    accounts = customer_accounts.Accounts(db)
    for role, contact in entry['contacts'].items():
        if contact['customer_id'] or not contact['fields']['name']:
            continue
        matches = customer_accounts.possible_matches(accounts, contact['fields'])
        if matches['total'] and entry['raw_contacts'][role].get('match_token') != matches['review_token']:
            raise ValueError(f'Review the possible {role} matches, then select a contact or confirm Create new.')
    a, b = (entry['contacts'][role] for role in ('sender', 'recipient'))
    au, bu = (entry['raw_contacts'][role].get('update') for role in ('sender', 'recipient'))
    if a['customer_id'] and a['customer_id'] == b['customer_id'] and au and bu and au != bu:
        raise ValueError('The same person has different profile edits in Send To and Charge To. Update one profile or keep the changes on this ticket only.')


def finish(pos, db, body, result, entry):
    recipient = entry['contacts']['recipient']
    rid = customer_accounts.links(db).get(recipient['customer_id'], recipient['customer_id'])
    buyer = db.execute('SELECT customer_id FROM orders WHERE entity_id=?', (result['entity_id'],)).fetchone()[0]
    if not rid and recipient['fields']['name']:
        rid = buyer if recipient['fields'] == entry['contacts']['sender']['fields'] else pos.create_customer_record(db, recipient['fields'])
    update = entry['raw_contacts']['recipient'].get('update')
    if update and not (rid == buyer and update == body.get('customer_update')):
        customer_updates.apply(pos, db, rid, update)
    db.execute('INSERT INTO quick_ticket_entries VALUES(?,?,?,?,?,?,?,?)',
        (result['entity_id'], staff.CURRENT.get().location, entry['paper_number'], rid,
         entry['order_day'], entry['payment_day'], entry['payment_state'], pos.now_iso()))
    evidence = {key: entry[key] for key in ('paper_number', 'order_day', 'payment_day', 'payment_state')}
    evidence['recipient_id'] = rid
    evidence['amounts'] = body['_quick_ticket']['amounts']
    pos.audit(db, 'orders', result['entity_id'], 'quick_ticket_entry', None, json.dumps(evidence))
    db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES(?,?,'Note',?,?,'clone')",
        (result['entity_id'], pos.now_iso(), 'Paper ticket entry' + (': ' + entry['paper_number'] if entry['paper_number'] else ''), staff.actor()))
    result.update(paper_number=entry['paper_number'], recipient_id=rid)


def quote(pos, raw):
    with closing(pos.get_db()) as db:
        db.execute('BEGIN')
        body, entry, priced, settings = prepare(pos, db, raw)
        accounts = customer_accounts.Accounts(db)
        matches, updates = {}, {}
        for role, contact in entry['contacts'].items():
            fields, cid = contact['fields'], contact['customer_id']
            if cid:
                current = customer_updates.mailing_fields(db.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
                if any(fields[key] != (current.get(key) or '') for key in FIELDS):
                    updates[role] = {'expected_revision': entry['raw_contacts'][role].get('record_revision'), 'fields': fields}
            elif fields['name']:
                matches[role] = customer_accounts.possible_matches(accounts, fields)
        return {'subtotal': str(priced.subtotal), 'discount': str(priced.discount), 'tax': str(priced.tax),
            'delivery': str(priced.delivery), 'credit_fee': str(priced.credit_fee), 'total': str(priced.total),
            'payment_total': str(priced.payment_total or 0) if entry['paid'] else '0',
            'matches': matches, 'updates': updates,
            'delivery_pending': False}


def install(pos):
    @pos.app.post('/api/quick-ticket/quote')
    async def quick_ticket_quote(request: Request):
        if denied := await pos.guard(request): return denied
        if staff.CURRENT.get().location is None: return JSONResponse({'error': 'Select a location.'}, 409)
        try:
            return await run_in_threadpool(quote, pos, await json_object(request, 128*1024))
        except (ValueError, ArithmeticError) as exc:
            return JSONResponse({'error': str(exc)}, 400)

    @pos.app.post('/api/quick-ticket/checkout')
    async def quick_ticket_checkout(request: Request):
        if denied := await pos.guard(request): return denied
        user = staff.CURRENT.get()
        if user.location is None or user.register is None:
            return JSONResponse({'error': 'Select a selling location and register.'}, 409)
        raw = await json_object(request, 128*1024)
        try:
            if not isinstance(raw.get('request_key'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', raw['request_key']):
                raise ValueError('Use a valid ticket save reference.')
            if not all(key in raw for key in ('expected_total', 'expected_payment_total')):
                raise ValueError('Review the paper amounts before saving.')
            with closing(pos.get_db()) as db:
                body, entry, _, _ = prepare(pos, db, raw, strict=True)
            return await pos.create_order_body(request, body, paper_entry=entry)
        except (ValueError, ArithmeticError) as exc:
            return JSONResponse({'error': str(exc)}, 400)
