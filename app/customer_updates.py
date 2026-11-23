"""Explicit, optimistic contact edits made while taking an order."""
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
