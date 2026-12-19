"""Literal substring search across customer profiles and scoped order records."""
from contextlib import closing
import json
import re

if __package__:
    from . import card_display, customer_accounts, fsn_orders
else:
    import card_display, customer_accounts, fsn_orders

PAGE_SIZE = 20
CUSTOMER_FIELDS = ('name', 'company', 'attention', 'fax', 'phone_home', 'phone_cell', 'email', 'phone', 'street', 'city', 'state', 'zip', 'country', 'billing_raw', 'shipping_raw')
ORDER_FIELDS = ('increment_id', 'customer_name', 'customer_email', 'billing_name', 'shipping_name',
                'sender_text', 'sender_lines', 'sender_email', 'recipient_text', 'recipient_lines', 'recipient_email', 'billing_addr_raw',
                'shipping_addr_raw', 'shipping_information', 'delivery_instructions', 'card_message',
                'occasion', 'order_type', 'channel_suffix', 'employee', 'designer', 'fsn_number', 'fsn_id',
                'delivery_date', 'order_date_disp')


def contains(alias, fields):
    return '(' + ' OR '.join(f"{alias}.{field} LIKE ? ESCAPE '\\'" for field in fields) + ')'


def phone_sql(field):
    for char in (' ', '-', '(', ')', '.', '+'):
        field = f"replace({field},'{char}','')"
    return field


def page_number(value):
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValueError('Choose a valid search results page.') from None
    if not 1 <= value <= 1000000:
        raise ValueError('Choose a valid search results page.')
    return value


class CardSearchError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def card_filter(db, user, query):
    """Bare digits augment normal search. An explicit card filter must never fall back to text."""
    term = (query or '').strip()
    only = term.lower().startswith('card:')
    if not (user and user.admin and user.allows('orders')):
        if only:
            raise CardSearchError(403, 'Card search requires administrator access.')
        return set(), False
    if only:
        term = term[5:].strip()
        if not re.fullmatch('[0-9]{4}', term):
            raise CardSearchError(400, 'Use card: followed by exactly four digits.')
    return card_display.matching_order_ids(db, term), only


def search(pos, query, params):
    if len(query) > 120:
        raise ValueError('Search text must be 120 characters or fewer.')
    order_page = page_number(params.get('orders_page', 1))
    customer_page = page_number(params.get('customers_page', 1))
    user = pos.staff.CURRENT.get()
    can_orders = bool(user and user.allows('orders'))
    can_customers = bool(user and (user.allows('account_history') or pos.staff.authorized(user, 'customer_lookup')))
    can_catalog = bool(user and pos.staff.authorized(user, 'catalog'))
    result = {'can_search_orders': can_orders, 'can_search_customers': can_customers, 'query': query, 'orders': [], 'customers': [], 'products': [], 'pages': [],
              'order_results': {'total': 0, 'page': order_page, 'page_size': PAGE_SIZE},
              'customer_results': {'total': 0, 'page': customer_page, 'page_size': PAGE_SIZE}}
    if not query:
        return result
    # A user's percent sign or underscore is text, not a request to match every record.
    literal = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    like = '%' + literal + '%'
    phone = re.sub(r'\D', '', query) if re.fullmatch(r'[+0-9().\s-]+', query) else ''
    with closing(pos.get_db()) as db:
        db.execute('BEGIN')
        cards, only = card_filter(db, user, query)
        if only:
            return _order_results(pos, db, user, result, cards)
        customer_clause = contains('c', CUSTOMER_FIELDS)
        customer_args = [like] * len(CUSTOMER_FIELDS)
        customer_clause = f"({customer_clause} OR EXISTS (SELECT 1 FROM addresses a WHERE a.owner_kind='customer' AND a.owner_id=CAST(c.customer_id AS TEXT) AND {contains('a', ('raw', 'street', 'city', 'state', 'zip'))}))"
        customer_args.extend([like] * 5)
        if len(phone) >= 3:
            customer_clause = f"({customer_clause} OR {phone_sql('c.phone')} LIKE ?)"
            customer_args.append('%' + phone + '%')
        matched_ids = {row[0] for row in db.execute('SELECT customer_id FROM customers c WHERE ' + customer_clause, customer_args)}
        aliases = customer_accounts.links(db)
        primary_ids = {aliases.get(cid, cid) for cid in matched_ids}
        buyer_ids = primary_ids | matched_ids | {cid for cid, primary in aliases.items() if primary in primary_ids}
        assigned_ids = [eid for eid, cid in customer_accounts.order_links(db).items() if cid in buyer_ids]
        customers_where = 'c.customer_id IN (SELECT value FROM json_each(?))'
        customers_arg = json.dumps(sorted(primary_ids))
        if can_customers:
            total = db.execute('SELECT count(*) FROM customers c WHERE ' + customers_where, (customers_arg,)).fetchone()[0]
            customer_page = min(customer_page, max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE))
            result['customer_results'].update(total=total, page=customer_page)
            result['customers'] = [dict(row) for row in db.execute(
                'SELECT customer_id,name,company,email,phone,street,city,state,zip FROM customers c WHERE ' + customers_where +
                ' ORDER BY name COLLATE NOCASE,customer_id LIMIT ? OFFSET ?',
                (customers_arg, PAGE_SIZE, (customer_page - 1) * PAGE_SIZE))]
        if can_catalog:
            result['products'] = [dict(row) for row in db.execute("""SELECT sku,name,price,category FROM catalog
                WHERE name LIKE ? ESCAPE '\\' OR sku LIKE ? ESCAPE '\\' ORDER BY name LIMIT 20""", (like, like))]
        if not can_orders:
            return result
        clause = contains('o', ORDER_FIELDS)
        args = [like] * len(ORDER_FIELDS)
        if len(phone) >= 3:
            clause = f"({clause} OR {phone_sql('o.sender_text')} LIKE ? OR {phone_sql('o.recipient_text')} LIKE ?)"
            args.extend(('%' + phone + '%', '%' + phone + '%'))
        clause = f'''({clause}
            OR o.customer_id IN (SELECT value FROM json_each(?))
            OR o.entity_id IN (SELECT value FROM json_each(?))
            OR EXISTS (SELECT 1 FROM addresses a WHERE a.owner_kind='order' AND a.owner_id=CAST(o.entity_id AS TEXT)
                       AND {contains('a', ('raw', 'street', 'city', 'state', 'zip'))})
            OR EXISTS (SELECT 1 FROM notes n WHERE n.entity_id=o.entity_id AND n.text LIKE ? ESCAPE '\\')
            OR EXISTS (SELECT 1 FROM order_items i WHERE i.entity_id=o.entity_id AND NOT i.voided
                       AND {contains('i', ('name', 'variant', 'sku', 'category'))}))'''
        args.extend((json.dumps(sorted(buyer_ids)), json.dumps(assigned_ids), *([like] * 10)))
        return _order_results(pos, db, user, result, cards, clause, args)


def _order_results(pos, db, user, result, cards, clause=None, args=None):
    order_page = result['order_results']['page']
    priority = ''
    if clause is None or cards:
        card_clause = 'o.entity_id IN (SELECT value FROM json_each(?))'
        card_arg = json.dumps(sorted(cards))
        if clause is None:
            clause, args = card_clause, [card_arg]
        else:
            clause = f'({clause} OR {card_clause})'
            args.append(card_arg)
            priority = card_clause + ' DESC,'
    clause += " AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=o.entity_id)"
    clause += ' AND NOT ' + fsn_orders.rejected_order('o')
    if pos.branch_id() is not None:
        clause += ' AND coalesce(o.selling_location_id,1)=?'
        args.append(pos.branch_id())
    if priority:
        args.append(card_arg)
    # Evaluate the text/notes/items predicates once. Fetch full details only for this page.
    matches = db.execute('SELECT o.entity_id FROM orders o WHERE ' + clause +
                         f' ORDER BY {priority}o.created_at DESC,o.entity_id DESC', args)
    total, page, ids = 0, 0, []
    while batch := matches.fetchmany(PAGE_SIZE):
        page += 1
        total += len(batch)
        # Keep only the requested page, or the last page for out-of-range requests.
        if page <= order_page:
            ids = [row[0] for row in batch]
    order_page = min(order_page, max(1, page))
    result['order_results'].update(total=total, page=order_page)
    result['orders'] = [dict(row) for row in db.execute('''SELECT o.entity_id,o.increment_id,o.detail_status,o.created_at,
        o.source,o.grand_total,o.selling_location_id,o.customer_name,
        substr((SELECT group_concat(i.name,', ') FROM order_items i WHERE i.entity_id=o.entity_id AND NOT i.voided),1,150) AS items_summary,
        substr(coalesce(o.recipient_text,'') || ' ' || coalesce(o.card_message,''),1,200) AS snippet
        FROM json_each(?) page JOIN orders o ON o.entity_id=page.value ORDER BY page.key''',
        (json.dumps(ids),))]
    if user.allows('account_history'):
        customer_accounts.add_order_account_links(db, result['orders'])
    for row in result['orders']:
        if row['entity_id'] in cards:
            row['card_match'] = True
    return result
