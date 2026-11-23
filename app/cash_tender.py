"""Cash handed over is independent of payment applied and store credit retained."""
if __package__:
    from . import financials, order_pricing
else:
    import financials, order_pricing

FIELDS = ('cash_received_cents', 'cash_tender_cents', 'cash_change_cents')


def quote(method, amount_cents, received=None):
    if method != 'cash':
        return {}
    if amount_cents is None and received in (None, ''):
        return {}
    amount_cents = amount_cents or 0
    if received is None or received == '':
        received_cents = amount_cents
    else:
        received_cents = financials.cents(order_pricing.amount(received, 'Cash received'))
    if amount_cents <= 0 and received_cents:
        raise ValueError('Enter the payment amount before entering cash received.')
    if received_cents < amount_cents:
        raise ValueError('Cash received is less than the payment amount.')
    return dict(zip(FIELDS, (received_cents, amount_cents, received_cents - amount_cents)))


def save(con, table, row_id, values):
    assert table in ('payments', 'proposal_payments')
    if values:
        con.execute(f"UPDATE {table} SET " + ','.join(key+'=?' for key in FIELDS) + ' WHERE id=?',
                    (*(values[key] for key in FIELDS), row_id))


def read(con, table, row_id):
    assert table in ('payments', 'proposal_payments')
    row = con.execute('SELECT ' + ','.join(FIELDS) + f' FROM {table} WHERE id=?', (row_id,)).fetchone()
    return {key: row[key] for key in FIELDS} if row and row[FIELDS[0]] is not None else {}


def collection_save(con, collection_id, values):
    row = con.execute('SELECT payment_id FROM invoice_collections WHERE id=?', (collection_id,)).fetchone()
    save(con, 'payments', row[0], values)


def replay(con, table, row_id, method, amount, received):
    """An old payment has no cash evidence; an unchanged old retry stays valid."""
    previous = read(con, table, row_id)
    if not previous and received in (None, ''):
        return previous, True
    current = quote(method, amount, received)
    return previous, previous == current
