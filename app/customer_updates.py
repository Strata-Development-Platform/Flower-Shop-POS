"""Explicit, optimistic customer contact edits for order intake and profile management."""
from hashlib import sha256
import json
import re

FIELDS = ('name', 'email', 'phone', 'phone_home', 'phone_cell', 'street', 'city', 'state', 'zip', 'country', 'company', 'attention')
DETAILS = ('grp', 'since', 'confirmed', 'account_lock', 'gender', 'fax', 'dob', 'vat')
TAX_FIELDS = ('tax_exempt', 'tax_exempt_id')
PROFILE_FIELDS = (*FIELDS, *DETAILS, 'billing_raw', 'shipping_raw', *TAX_FIELDS)
POSTAL = {'street', 'city', 'state', 'zip', 'country'}
ATTN = re.compile(r'^\s*(?:attn\.?|attention)\s*:\s*(.+?)\s*$', re.I)


def mailing_fields(record):
    """Expose labeled imported lines without rewriting the archive on read."""
    result = dict(record)
    attention = result.get('attention') or None
    for key in ('street', 'billing_raw'):
        value = result.get(key) or ''
        if not re.search(r'(?:attn\.?|attention)\s*:', value, re.I):
            continue
        kept = []
        # Only separate explicitly labeled lines. Preserve other names, units
        # and punctuation, including commas in department names.
        lines = re.split(r'\r?\n|<br\s*/?>|,\s*(?=(?:attn\.?|attention)\s*:)', value, flags=re.I)
        for line in lines:
            match = ATTN.fullmatch(line)
            if match:
                parts = re.split(r',\s*(?=\d+\s|P\.?\s*O\.?\s+Box\b)', match[1], maxsplit=1, flags=re.I)
                if attention is None or parts[0].casefold() == attention.casefold():
                    attention = parts[0]
                    kept.extend(parts[1:])
                    continue
            kept.append(line)
        result[key] = '\n'.join(kept).strip()
    result['attention'] = attention or ''
    return result


def mailing_address(record, *, include_attention=True):
    row = mailing_fields(record)
    city_state = ', '.join(str(row[k]).strip() for k in ('city', 'state') if row.get(k))
    locality = ' '.join(str(v).strip() for v in (city_state, row.get('zip')) if v)
    structured = '\n'.join(v.strip() for v in (row.get('street'), locality) if v)
    address = row.get('billing_raw') if row.get('billing_custom') else structured or row.get('billing_raw')
    if include_attention and row['attention']:
        return '\n'.join(filter(None, ('Attn: ' + row['attention'], address)))
    return address


def clean(fields, *, profile_edit=False):
    if not isinstance(fields, dict) or set(fields) - set(PROFILE_FIELDS if profile_edit else FIELDS):
        raise ValueError('Enter valid customer contact fields.')
    result = {}
    for key, value in fields.items():
        if key == 'tax_exempt':
            if type(value) is not bool:
                raise ValueError('Choose whether the customer is tax exempt.')
            result[key] = int(value)
            continue
        if value is None:
            value = ''
        if not isinstance(value, str) or '\0' in value or len(value) > {'street': 2000, 'billing_raw': 4000, 'shipping_raw': 4000}.get(key, 254):
            raise ValueError('Enter valid customer contact details.')
        if key == 'tax_exempt_id' and any(not c.isprintable() for c in value):
            raise ValueError('Enter a tax exemption ID on one line.')
        if key == 'attention':
            if any(c in value for c in '\r\n'):
                raise ValueError('Enter the attention name on one line.')
            value = re.sub(r'^\s*(?:attn\.?|attention)\s*:\s*', '', value, flags=re.I)
        result[key] = value.strip()
    if 'name' in result and not result['name']:
        raise ValueError('Customer name is required.')
    return result


def metadata(con, cid):
    row = con.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone()
    if not row:
        return {}
    record = dict(row)
    material = {key: record.get(key) for key in (*FIELDS, 'billing_raw', 'billing_custom')}
    return {'record_revision': sha256(json.dumps(material, sort_keys=True).encode()).hexdigest(),
            'attention': mailing_fields(record)['attention'],
            'phone_home': record.get('phone_home'), 'phone_cell': record.get('phone_cell'),
            'tax_exempt': bool(record.get('tax_exempt') and str(record.get('tax_exempt_id') or '').strip())}


def apply(pos, con, cid, update):
    if not cid or not isinstance(update, dict) or set(update) != {'expected_revision', 'fields'}:
        raise ValueError('Select the customer whose contact record should be updated.')
    if update['expected_revision'] != metadata(con, cid).get('record_revision'):
        raise ValueError('The customer record changed. Select the customer again and review your edits.')
    fields = clean(update['fields'])
    write_changes(pos, con, cid, fields)


def write_changes(pos, con, cid, fields):
    old = dict(con.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
    current = mailing_fields(old)
    if set(fields) & set(TAX_FIELDS):
        updated = {**current, **fields}
        if updated.get('tax_exempt') and not str(updated.get('tax_exempt_id') or '').strip():
            raise ValueError('A tax exemption ID is required when tax-exempt status is selected.')
        if not updated.get('tax_exempt'):
            fields['tax_exempt_id'] = ''
    fields = {key:value for key,value in fields.items() if value != (current.get(key) or '')}
    billing_changed = bool(fields.keys() & (POSTAL | {'attention', 'billing_raw'}))
    if billing_changed:
        # Move a legacy attention line into its own field on the first address edit.
        updated = {**current, **fields}
        if 'billing_raw' in fields:
            updated['billing_custom'] = int(bool(fields['billing_raw']))
        if not updated.get('billing_custom') and (POSTAL & fields.keys() or 'billing_raw' in fields):
            updated['billing_raw'] = mailing_address({**updated, 'billing_raw': None}, include_attention=False)
        for key in ('attention', 'street', 'billing_raw', 'billing_custom'):
            if updated.get(key) != old.get(key):
                fields[key] = updated.get(key)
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
    if billing_changed:
        current = dict(con.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
        address = mailing_address(current)
        con.execute("DELETE FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind='billing'", (str(cid),))
        con.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw,street,city,state,zip) VALUES('customer',?,'billing',?,?,?,?,?)",
                    (str(cid), address, current['street'], current['city'], current['state'], current['zip']))

    if 'shipping_raw' in fields:
        con.execute("DELETE FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind='shipping'", (str(cid),))
        if fields['shipping_raw']:
            con.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw) VALUES('customer',?,'shipping',?)",
                        (str(cid), fields['shipping_raw']))

    if before is not None and customer_accounts.Accounts(con, order_rows=order_rows).order_accounts != before:
        raise StaleProfile('This email would move existing guest orders between accounts. Review and link those orders before saving. Your edits have not been saved.')


def remember(pos, db, cid, record):
    db.execute('INSERT INTO customer_contact_versions(customer_id,profile,created_at) VALUES(?,?,?)',
               (cid, json.dumps(record), pos.now_iso()))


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
    editable = mailing_fields(record)
    return {**{key: editable.get(key) for key in PROFILE_FIELDS}, 'customer_id': cid,
            'tax_exempt': bool(record.get('tax_exempt')), 'billing_custom': bool(record.get('billing_custom')), 'account_key': customer_accounts.account_key(cid),
            'record_revision': sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()}


def save_profile(pos, db, cid, body):
    if not isinstance(body, dict) or set(body) != {'expected_revision', 'fields'}:
        raise ValueError('Review the customer profile before saving.')
    current = profile(db, cid)
    if current['customer_id'] != cid or current['record_revision'] != body['expected_revision']:
        raise StaleProfile('This profile changed or was merged. Close and reopen Edit profile to review the saved details. Your edits have not been saved.')
    write_changes(pos, db, cid, clean(body['fields'], profile_edit=True))
    return profile(db, cid)
