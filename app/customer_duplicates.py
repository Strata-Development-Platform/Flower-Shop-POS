"""Administrator-reviewed customer merges with retained source profiles and balance checks."""
from collections import defaultdict
from difflib import SequenceMatcher
from hashlib import sha256
import hmac
import json
import re
import unicodedata

if __package__:
    from . import customer_accounts, customer_updates, financials, print_contacts, receivables, store_credit
else:
    import customer_accounts, customer_updates, financials, print_contacts, receivables, store_credit

SCHEMA = """CREATE TABLE IF NOT EXISTS customer_merge_history (
    id INTEGER PRIMARY KEY, request_key TEXT NOT NULL UNIQUE, payload_hash TEXT NOT NULL,
    primary_customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    duplicate_customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    staff_id INTEGER NOT NULL REFERENCES staff_accounts(id), created_at TEXT NOT NULL,
    snapshot TEXT NOT NULL, result TEXT NOT NULL)"""
CONTACT_SCHEMA = """CREATE TABLE IF NOT EXISTS customer_contact_versions (
    id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    profile TEXT NOT NULL, created_at TEXT NOT NULL)"""
FIELDS = {'name': 'Name', 'email': 'Email', 'phone': 'Primary phone', 'phone_home': 'Home phone',
          'phone_cell': 'Cell phone', 'company': 'Company', 'attention': 'Attn', 'fax': 'Fax', 'billing_address': 'Billing address',
          'shipping_address': 'Other saved delivery address'}
ADDRESS = ('street', 'city', 'state', 'zip', 'country')
SUFFIXES = {'street':'st', 'road':'rd', 'avenue':'ave', 'boulevard':'blvd', 'drive':'dr', 'lane':'ln',
            'highway':'hwy', 'court':'ct', 'circle':'cir', 'apartment':'apt', 'suite':'ste'}


class StaleMerge(ValueError):
    pass


def normalized(value):
    value = unicodedata.normalize('NFKD', str(value or '').casefold())
    return ' '.join(re.findall(r'[^\W_]+', ''.join(c for c in value if not unicodedata.combining(c))))


def names(profile):
    return ' '.join(sorted(normalized(profile.get('name')).split()))


def numbers(profile):
    values = set()
    for field in ('phone', 'phone_home', 'phone_cell'):
        for match in re.finditer(r'(?<!\d)' + print_contacts.PHONE_NUMBER + r'(?!\d)', str(profile.get(field) or '')):
            digits = re.sub(r'\D', '', re.split(r'\s*(?:ext\.?|x|#)\s*\d+$', match[0], flags=re.I)[0])
            if len(digits) == 11 and digits.startswith('1'):
                digits = digits[1:]
            if 7 <= len(digits) <= 15:
                values.add(digits)
    return values


def address_key(profile):
    street = str(profile.get('street') or '').strip()
    city, state, postal = (normalized(profile.get(key)) for key in ('city', 'state', 'zip'))
    raw_country = ''
    if not street:
        raw = list(print_contacts.postal_lines(profile.get('billing_raw')))
        if raw and normalized(raw[-1]) in ('us','usa','united states','united states of america','canada'):
            raw_country = 'ca' if normalized(raw[-1]) == 'canada' else 'us'
            raw.pop()
        for index in range(len(raw)-1, -1, -1):
            match = re.fullmatch(r'(.+?),?\s+([A-Za-z]{2})\s+(\d{5}(?:-\d{4})?)', raw[index])
            if match:
                city, state, postal = map(normalized, match.groups())
                raw = raw[:index]
                break
        first = next((index for index,line in enumerate(raw) if re.match(r'^(?:\d+\w*\s|P\.?\s*O\.?\s*Box\s+\d)',line,re.I)),None)
        if first is not None:
            street = '\n'.join(raw[first:])
    street = ' '.join(SUFFIXES.get(word, word) for word in normalized(street).split())
    if len(street) < 5 or not re.search(r'\d', street) or not (postal or city and state):
        return None
    if re.fullmatch(r'\d{5}(?: \d{4})?', postal):
        postal = postal[:5]
    postal = postal.replace(' ', '')
    country = normalized(profile.get('country')) or raw_country
    if country in ('us','usa','united states','united states of america'):
        country = 'us'
    return street, postal or (city + ' ' + state), country


def pair_evidence(left, right):
    evidence, score = set(), 0
    for a in left:
        for b in right:
            one, two = names(a), names(b)
            same_name = bool(one and one == two)
            similar = bool(one and two and min(len(one),len(two)) >= 5 and SequenceMatcher(None,one,two).ratio() >= .86)
            shared_phone = bool(numbers(a) & numbers(b))
            first, second = address_key(a), address_key(b)
            shared_address = bool(first and second and first[:2] == second[:2]
                                  and (not first[2] or not second[2] or first[2] == second[2]))
            if same_name: evidence.add('Same name')
            elif similar: evidence.add('Similar name')
            if shared_phone: evidence.add('Same phone')
            if shared_address: evidence.add('Same billing address')
            score = max(score, (35 if same_name else 20 if similar else 0) + 40*shared_phone + 30*shared_address)
    return sorted(evidence), score


def candidates(db, term='', page=1, page_size=50):
    accounts = customer_accounts.Accounts(db)
    profiles = accounts.profiles
    indexes = defaultdict(set)
    selected = set()
    needle = normalized(term)
    digits = re.sub(r'\D', '', term)
    for key, members in accounts.members.items():
        if not needle or any(needle in normalized(' '.join(str(value or '') for value in member.values()))
                             or len(digits) >= 3 and any(digits in number for number in numbers(member)) for member in members):
            selected.add(key)
        for profile in members:
            name = names(profile)
            if name: indexes[('name', name)].add(key)
            words = normalized(profile.get('name')).split()
            if len(words) > 1:
                for word in words: indexes[('similar', word, words[0][0])].add(key)
            for number in numbers(profile): indexes[('phone', number)].add(key)
            if address := address_key(profile): indexes[('address', *address[:2])].add(key)
    pairs = set()
    for group in indexes.values():
        if len(group) < 2: continue
        for first in group & selected:
            for second in group:
                if first != second: pairs.add(tuple(sorted((first, second))))
    rows = []
    for first, second in pairs:
        reasons, score = pair_evidence(accounts.members[first], accounts.members[second])
        if not reasons: continue
        rows.append({'primary': {field:profiles[first].get(field) for field in ('customer_id','name','phone','email','street','city')},
                     'duplicate': {field:profiles[second].get(field) for field in ('customer_id','name','phone','email','street','city')},
                     'reasons':reasons, 'score':score,
                     'confidence':'Strong match' if score >= 65 else 'Possible match'})
    rows.sort(key=lambda row:(-row['score'],normalized(row['primary']['name']),row['primary']['customer_id'],row['duplicate']['customer_id']))
    size = max(1, len(rows)) if page_size == 'all' else page_size
    page = min(page, max(1, (len(rows) + size - 1) // size))
    return {'rows':rows[(page-1)*size:page*size], 'total':len(rows), 'page':page, 'page_size':size}


def field_value(profile, key):
    if key in ('attention', 'billing_address'):
        profile = customer_updates.mailing_fields(profile)
    if key == 'billing_address':
        if profile.get('billing_custom'):
            return profile.get('billing_raw') or ''
        return '\n'.join(str(profile.get(field) or '') for field in ADDRESS).strip() or profile.get('billing_raw') or ''
    if key == 'shipping_address': return profile.get('shipping_raw') or ''
    return profile.get(key) or ''


def ids_from(body):
    primary = body.get('primary_id')
    duplicates = body.get('duplicate_ids', [body.get('duplicate_id')])
    if (type(primary) is not int or primary <= 0 or not isinstance(duplicates, list)
            or not 1 <= len(duplicates) <= 249
            or any(type(cid) is not int or cid <= 0 for cid in duplicates)
            or len(set(duplicates)) != len(duplicates) or primary in duplicates):
        raise ValueError('Choose a main account and up to 249 different duplicate accounts.')
    return primary, duplicates


def summary(db, report, cid):
    key = customer_accounts.account_key(cid)
    overview, invoices = report.customer_summary(key)
    members = sorted({row['customer_id'] for row in report.accounts.members[key]})
    ids = sorted(row['entity_id'] for row in report.accounts.orders[key])
    proposals = list(db.execute('SELECT entity_id FROM proposals WHERE primary_customer_id IN (SELECT value FROM json_each(?))', (json.dumps(members),)))
    return {'order_count':len(ids), 'payment_count':db.execute('SELECT count(*) FROM payments WHERE entity_id IN (SELECT value FROM json_each(?))',(json.dumps(ids),)).fetchone()[0],
            'open_balance_cents':financials.cents(overview['open_balance']), 'store_credit_cents':store_credit.balance(db,cid),
            'unverified_invoices':sum(row['open_balance'] is None for row in invoices.values()),
            'current_review_count':overview['current_review_count'], 'archive_review_count':overview['archive_review_count'],
            'proposal_count':len(proposals), 'profile_count':len(members)}


def merge_contacts(pos, db, primary, duplicates, profiles, choices):
    selected = {key:next(profile for profile in profiles if profile['customer_id'] == source) for key,source in choices.items()}
    updates = {key:profile.get(key) for key,profile in selected.items() if key not in ('billing_address','shipping_address')}
    updates['attention'] = field_value(selected['attention'], 'attention')
    billing = customer_updates.mailing_fields(selected['billing_address'])
    updates.update({key:billing.get(key) for key in ADDRESS})
    updates['billing_raw'] = billing.get('billing_raw')
    updates['billing_custom'] = billing.get('billing_custom')
    updates['shipping_raw'] = selected['shipping_address'].get('shipping_raw')
    if not str(updates.get('name') or '').strip(): raise ValueError('Choose a nonempty customer name for the merged account.')
    previous = next(profile for profile in profiles if profile['customer_id'] == primary)
    changes = {key:value for key,value in updates.items() if previous.get(key) != value}
    if changes:
        db.execute('INSERT INTO customer_contact_versions(customer_id,profile,created_at) VALUES(?,?,?)', (primary,json.dumps(previous),pos.now_iso()))
        db.execute('UPDATE customers SET '+','.join(key+'=?' for key in changes)+' WHERE customer_id=?',(*changes.values(),primary))
    for duplicate in duplicates:
        customer_accounts.merge(db,primary,duplicate)


def preview(pos, db, body, *, ledger=None):
    primary, duplicates = ids_from(body)
    roots = [primary, *duplicates]
    aliases = customer_accounts.links(db)
    if any(cid in aliases for cid in roots):
        raise StaleMerge('These accounts have already been linked. Refresh the duplicate search.')
    raw = {row['customer_id']:dict(row) for row in db.execute('SELECT * FROM customers')}
    if any(cid not in raw for cid in roots): raise ValueError('Customer account not found.')
    members = [cid for cid in raw if aliases.get(cid,cid) in roots]
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_test_accounts'").fetchone():
        test_ids = {row[0] for row in db.execute('SELECT customer_id FROM cardpointe_test_accounts')}
        if test_ids.intersection(members):
            raise ValueError('Sandbox test accounts cannot be merged with other customer accounts.')
    members.sort(key=lambda cid:(cid != primary,cid not in duplicates,cid))
    profiles = [raw[cid] for cid in members]
    requested = body.get('choices', {})
    if not isinstance(requested,dict) or set(requested)-set(FIELDS) or any(type(value) is not int or value not in members for value in requested.values()):
        raise ValueError('Choose contact details from the accounts being merged.')
    def default_source(key):
        populated = [row for row in profiles if field_value(row,key)]
        if key == 'billing_address':
            populated = [row for row in populated if row.get('street') or row.get('billing_raw')] or populated
        return populated[0]['customer_id'] if populated else primary
    choices = {key:requested.get(key, default_source(key)) for key in FIELDS}
    fields = [{'key':key,'label':label,'source_id':choices[key],
               'values':[{'customer_id':row['customer_id'],'value':field_value(row,key)} for row in profiles],
               'conflict':len({normalized(field_value(row,key)) for row in profiles if field_value(row,key)})>1} for key,label in FIELDS.items()]
    ledger = financials.OrderLedger(db) if ledger is None else ledger
    before = receivables.Receivables(db,ledger)
    summaries = [summary(db,before,cid) for cid in roots]
    expected = {key:sum(row[key] for row in summaries) for key in summaries[0]}
    addresses = [dict(row) for row in db.execute("SELECT * FROM addresses WHERE owner_kind='customer' AND owner_id IN (SELECT CAST(value AS TEXT) FROM json_each(?)) ORDER BY id", (json.dumps(members),))]
    expected_orders = {eid:customer_accounts.account_key(primary) if key in {customer_accounts.account_key(cid) for cid in duplicates} else key
                       for eid,key in before.accounts.order_accounts.items()}
    db.execute('SAVEPOINT customer_merge_preview')
    try:
        merge_contacts(pos,db,primary,duplicates,profiles,choices)
        after = receivables.Receivables(db,ledger)
        combined = summary(db,after,primary)
        changed_orders = sorted(eid for eid in expected_orders.keys() | after.accounts.order_accounts.keys()
                                if expected_orders.get(eid) != after.accounts.order_accounts.get(eid))
    finally:
        db.execute('ROLLBACK TO customer_merge_preview')
        db.execute('RELEASE customer_merge_preview')
    blockers = []
    if expected != combined: blockers.append('The combined balances or record counts do not match. Review the accounts before merging.')
    if changed_orders: blockers.append('This merge would also reassign guest or unrelated orders. Link and review those orders before merging.')
    ids = [row['entity_id'] for key in map(customer_accounts.account_key, roots) for row in before.accounts.orders[key]]
    evidence = {}
    for table in ('orders','payments','invoice_collections','invoice_adjustments'):
        column = 'entity_id'
        evidence[table] = [dict(row) for row in db.execute(f'SELECT * FROM {table} WHERE {column} IN (SELECT value FROM json_each(?)) ORDER BY rowid',(json.dumps(ids),))]
    evidence['credit'] = [store_credit.history(db,cid) for cid in roots]
    result = {'primary_id':primary, 'duplicate_id':duplicates[0], 'duplicate_ids':duplicates, 'profiles':profiles, 'fields':fields, 'choices':choices,
              'before':summaries, 'combined':combined, 'expected':expected, 'blockers':blockers,
              'additional_order_ids':changed_orders[:50], 'addresses':addresses}
    material = json.dumps([result,aliases,evidence,expected_orders],sort_keys=True,default=str)
    result['digest'] = hmac.new(pos.SECRET,material.encode(),sha256).hexdigest()
    return result


def previous_merge(pos, db, body):
    key = body.get('request_key')
    if not isinstance(key,str) or not re.fullmatch(r'[a-f0-9]{32}',key) or body.get('confirmed') is not True:
        raise ValueError('Review and confirm the merge with a unique request reference.')
    payload = sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
    previous = db.execute('SELECT * FROM customer_merge_history WHERE request_key=?',(key,)).fetchone()
    actor = pos.staff.CURRENT.get().id
    if previous:
        if previous['payload_hash'] != payload or previous['staff_id'] != actor:
            raise StaleMerge('This merge reference has already been used.')
        return payload, {**json.loads(previous['result']), 'replayed':True}
    return payload, None


def apply_review(pos, db, review, request_key, payload, result):
    primary, duplicates = review['primary_id'], review['duplicate_ids']
    merge_contacts(pos,db,primary,duplicates,review['profiles'],review['choices'])
    snapshot = {'profiles':review['profiles'],'addresses':review['addresses'],'choices':review['choices'],
                'before':review['before'],'combined':review['combined']}
    for index, duplicate in enumerate(duplicates):
        key = request_key if index == 0 else sha256(f'{request_key}:{index}'.encode()).hexdigest()[:32]
        saved = db.execute('INSERT INTO customer_merge_history(request_key,payload_hash,primary_customer_id,duplicate_customer_id,staff_id,created_at,snapshot,result) VALUES(?,?,?,?,?,?,?,?)',
                   (key,payload,primary,duplicate,pos.staff.CURRENT.get().id,pos.now_iso(),json.dumps(snapshot),json.dumps(result)))
        pos.audit(db,'customer_account_links',duplicate,'primary_customer_id',None,primary)
        pos.audit(db,'customer_merge_history',saved.lastrowid,'reviewed_merge',None,json.dumps(result))


def merge(pos, db, body):
    ids_from(body)
    payload, previous = previous_merge(pos, db, body)
    if previous: return previous
    review = preview(pos,db,body)
    if not isinstance(body.get('digest'),str) or not hmac.compare_digest(body['digest'],review['digest']):
        raise StaleMerge('Customer accounts or balances changed. Review the merge again.')
    if review['blockers']: raise StaleMerge(' '.join(review['blockers']))
    result = {'ok':True,'account_key':customer_accounts.account_key(review['primary_id']),
              'primary_id':review['primary_id'], 'duplicate_id':review['duplicate_id'],
              'duplicate_ids':review['duplicate_ids'],'combined':review['combined']}
    apply_review(pos,db,review,body['request_key'],payload,result)
    return result


def batch_preview(pos, db, body):
    groups = body.get('groups')
    if not isinstance(groups,list) or not 1 <= len(groups) <= 250 or any(not isinstance(group,dict) for group in groups):
        raise ValueError('Select between 1 and 250 duplicate groups.')
    seen = set()
    for group in groups:
        primary, duplicates = ids_from(group)
        ids = {primary, *duplicates}
        if seen & ids: raise ValueError('Each account can belong to only one selected merge group.')
        seen.update(ids)
    ledger = financials.OrderLedger(db)
    reviews = []
    db.execute('SAVEPOINT customer_batch_preview')
    try:
        for group in groups:
            review = preview(pos,db,group,ledger=ledger)
            reviews.append(review)
            if not review['blockers']:
                merge_contacts(pos,db,review['primary_id'],review['duplicate_ids'],review['profiles'],review['choices'])
    finally:
        db.execute('ROLLBACK TO customer_batch_preview')
        db.execute('RELEASE customer_batch_preview')
    digest = hmac.new(pos.SECRET,json.dumps(reviews,sort_keys=True,default=str).encode(),sha256).hexdigest()
    return {'groups':reviews,'digest':digest,'blocked':any(review['blockers'] for review in reviews),
            'merge_count':sum(len(review['duplicate_ids']) for review in reviews)}


def batch_merge(pos, db, body):
    payload, previous = previous_merge(pos,db,body)
    if previous: return previous
    review = batch_preview(pos,db,body)
    if not isinstance(body.get('digest'),str) or not hmac.compare_digest(body['digest'],review['digest']):
        raise StaleMerge('Customer accounts or balances changed. Review the selected merges again.')
    if review['blocked']: raise StaleMerge('A selected group needs review. No accounts have been merged.')
    result = {'ok':True,'merge_count':review['merge_count'],'groups':[
        {'account_key':customer_accounts.account_key(group['primary_id']),'primary_id':group['primary_id'],
         'duplicate_ids':group['duplicate_ids'],'combined':group['combined']} for group in review['groups']]}
    for index, group in enumerate(review['groups']):
        key = body['request_key'] if index == 0 else sha256(f"{body['request_key']}:group:{index}".encode()).hexdigest()[:32]
        apply_review(pos,db,group,key,payload,result)
    return result


def install(pos):
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from contextlib import closing
    from starlette.concurrency import run_in_threadpool
    if __package__:
        from .request_payloads import STANDARD_JSON_LIMIT, json_object
    else:
        from request_payloads import STANDARD_JSON_LIMIT, json_object

    @pos.app.get('/api/admin/customer-duplicates')
    async def customer_duplicate_candidates(request: Request):
        if denied := await pos.guard(request): return denied
        try:
            page = max(1,int(request.query_params.get('page','1')))
            term = request.query_params.get('q','').strip()[:254]
            size = request.query_params.get('page_size','50')
            size = 'all' if size == 'all' else int(size)
            if size != 'all' and size not in (25,50,100,250): raise ValueError()
        except ValueError: return JSONResponse({'error':'Choose a valid page.'},400)
        def load():
            with closing(pos.get_db()) as db, db:
                db.execute('BEGIN')
                return candidates(db,term,page,size)
        return await run_in_threadpool(load)

    @pos.app.post('/api/admin/customer-duplicates/{operation}')
    async def customer_duplicate_action(operation: str, request: Request):
        if denied := await pos.guard(request): return denied
        body = await json_object(request,STANDARD_JSON_LIMIT)
        if operation not in ('preview','merge','batch-preview','batch-merge'): return JSONResponse({'error':'Unknown merge action.'},404)
        def process():
            with closing(pos.get_rw()) as db:
                db.execute('BEGIN IMMEDIATE')
                try:
                    handler = {'preview':preview,'merge':merge,'batch-preview':batch_preview,'batch-merge':batch_merge}[operation]
                    result = handler(pos,db,body)
                    if operation in ('merge','batch-merge'): db.commit()
                    return result
                except StaleMerge as exc: return JSONResponse({'error':str(exc)},409)
                except ValueError as exc: return JSONResponse({'error':str(exc)},400)
        return await run_in_threadpool(process)

    @pos.app.get('/api/admin/customer-merge-history')
    async def customer_duplicate_history(request: Request):
        if denied := await pos.guard(request): return denied
        with closing(pos.get_db()) as db:
            return {'rows':[{**row,'snapshot':json.loads(row['snapshot'])} for row in db.execute(
                'SELECT h.id,h.primary_customer_id,h.duplicate_customer_id,h.created_at,h.snapshot,s.name AS actor FROM customer_merge_history h JOIN staff_accounts s ON s.id=h.staff_id ORDER BY h.id DESC LIMIT 50')]}
