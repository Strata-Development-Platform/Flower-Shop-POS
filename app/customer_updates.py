"""Explicit, optimistic customer contact edits for order intake and profile management."""
from hashlib import sha256
import json

FIELDS = ('name', 'email', 'phone', 'phone_home', 'phone_cell', 'street', 'city', 'state', 'zip', 'country', 'company')


def clean(fields):
    if not isinstance(fields, dict) or set(fields) - set(FIELDS):
        raise ValueError('Enter valid customer contact fields.')
    result = {}
    for key, value in fields.items():
        if value is None:
            value = ''
        if not isinstance(value, str) or '\0' in value or len(value) > (2000 if key == 'street' else 254):
            raise ValueError('Enter valid customer contact details.')
        result[key] = value.strip()
    if 'name' in result and not result['name']:
        raise ValueError('Customer name is required.')
    return result


def metadata(con, cid):
    row = con.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone()
    if not row:
        return {}
    record = dict(row)
    material = {key: record.get(key) for key in (*FIELDS, 'billing_raw')}
    return {'record_revision': sha256(json.dumps(material, sort_keys=True).encode()).hexdigest(),
            'phone_home': record.get('phone_home'), 'phone_cell': record.get('phone_cell')}


def apply(pos, con, cid, update):
    if not cid or not isinstance(update, dict) or set(update) != {'expected_revision', 'fields'}:
        raise ValueError('Select the customer whose contact record should be updated.')
    if update['expected_revision'] != metadata(con, cid).get('record_revision'):
        raise ValueError('The customer record changed. Select the customer again and review your edits.')
    fields = clean(update['fields'])
    if not fields:
        return
    old = dict(con.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
    fields = {key:value for key,value in fields.items() if value != (old.get(key) or '')}
    if not fields:
        return
    if __package__:
        from . import customer_accounts
    else:
        import customer_accounts
    if 'name' in fields:
        if __package__:
            from . import cardpointe_test_accounts
        else:
            import cardpointe_test_accounts
        cardpointe_test_accounts.validate_rename(con, cid, fields['name'])
    order_rows = list(con.execute('SELECT * FROM orders')) if 'email' in fields else None
    before = customer_accounts.Accounts(con, order_rows=order_rows).order_accounts if order_rows is not None else None
    remember(pos, con, cid, old)
    con.execute('UPDATE customers SET ' + ','.join(key + '=?' for key in fields) + ' WHERE customer_id=?', (*fields.values(), cid))
    for key, value in fields.items():
        if (old.get(key) or '') != value:
            pos.audit(con, 'customers', cid, key, old.get(key), value)
    if set(fields) & {'street', 'city', 'state', 'zip', 'country', 'company'}:
        current = dict(con.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
        address = pos.customer_address({**current, 'billing_raw': None})
        con.execute('UPDATE customers SET billing_raw=? WHERE customer_id=?', (address, cid))
        con.execute("DELETE FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind='billing'", (str(cid),))
        con.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip) VALUES('customer',?,'billing',?,?,?,?,?)",
                    (str(cid), address, current['street'], current['city'], current['state'], current['zip']))

    if before is not None and customer_accounts.Accounts(con, order_rows=order_rows).order_accounts != before:
        raise StaleProfile('This email would move existing guest orders between accounts. Review and link those orders before saving. Your edits have not been saved.')


def remember(pos, db, cid, record):
    db.execute('INSERT INTO customer_contact_versions(customer_id,profile,created_at) VALUES(?,?,?)',
               (cid, json.dumps(record), pos.now_iso()))


PROFILE_FIELDS = (*FIELDS, 'shipping_raw')


class StaleProfile(ValueError):
    pass


def profile(db, cid):
    """Read the current primary profile, including an optimistic save revision."""
    if __package__:
        from . import customer_accounts
    else:
        import customer_accounts
    cid = customer_accounts.links(db).get(cid, cid)
    row = db.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone()
    if row is None:
        raise LookupError('Customer profile not found.')
    record = dict(row)
    return {**{key: record.get(key) for key in PROFILE_FIELDS}, 'customer_id': cid,
            'billing_raw': record.get('billing_raw'), 'account_key': customer_accounts.account_key(cid),
            'record_revision': sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()}


def save_profile(pos, db, cid, body):
    if __package__:
        from . import customer_accounts
    else:
        import customer_accounts
    if not isinstance(body, dict) or set(body) != {'expected_revision', 'fields'}:
        raise ValueError('Review the customer profile before saving.')
    current = profile(db, cid)
    if current['customer_id'] != cid or current['record_revision'] != body['expected_revision']:
        raise StaleProfile('This profile changed or was merged. Close and reopen Edit profile to review the saved details. Your edits have not been saved.')
    fields = body['fields']
    if not isinstance(fields, dict) or set(fields) - set(PROFILE_FIELDS):
        raise ValueError('Enter valid customer contact fields.')
    contact = clean({key: value for key, value in fields.items() if key in FIELDS})
    if 'shipping_raw' in fields:
        shipping = fields['shipping_raw']
        if shipping is None:
            shipping = ''
        if not isinstance(shipping, str) or '\0' in shipping or len(shipping) > 4000:
            raise ValueError('Enter a valid saved delivery address.')
        contact['shipping_raw'] = shipping.strip()
    changes = {key: value for key, value in contact.items() if value != (current.get(key) or '')}
    if not changes:
        return current
    previous = dict(db.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
    basic = {key: value for key, value in changes.items() if key in FIELDS}
    if not basic:
        remember(pos, db, cid, previous)
    apply(pos, db, cid, {'expected_revision': metadata(db, cid)['record_revision'], 'fields': basic})
    if 'shipping_raw' in changes:
        value = changes['shipping_raw']
        db.execute('UPDATE customers SET shipping_raw=? WHERE customer_id=?', (value, cid))
        pos.audit(db, 'customers', cid, 'shipping_raw', previous.get('shipping_raw'), value)
        db.execute("DELETE FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind='shipping'", (str(cid),))
        if value:
            db.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw) VALUES('customer',?,'shipping',?)", (str(cid), value))
    saved = profile(db, cid)
    if previous.get('billing_raw') != saved.get('billing_raw'):
        pos.audit(db, 'customers', cid, 'billing_raw', previous.get('billing_raw'), saved.get('billing_raw'))
    return saved
