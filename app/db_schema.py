"""Create and upgrade POS tables shared by the installer and application."""
if __package__:
    from . import (address_shortcuts, customer_duplicates, customer_email, delivery_log, imported_payments, late_fees, fsn, fsn_orders, fsn_reference, phone_notifications, order_designers, order_intake,
                   order_refunds, gateway_attempts, gateway_reversals, gateway_refunds, gateway_collection_refunds, gateway_recovery_drafts, cardpointe_pos_checkout, cardpointe_sandbox_cleanup, cardpointe_test_accounts, payment_types, proposal_contracts, proposal_images, staff,
                   statement_email, storefront, stripe_terminal_actions, terminal_print_queue, timeclock, wire_out)
else:
    import address_shortcuts, customer_duplicates, customer_email, delivery_log, imported_payments, late_fees, fsn, fsn_orders, fsn_reference, phone_notifications, order_designers, order_intake
    import order_refunds, gateway_attempts, gateway_reversals, gateway_refunds, gateway_collection_refunds, gateway_recovery_drafts, cardpointe_pos_checkout, cardpointe_sandbox_cleanup, cardpointe_test_accounts, payment_types, proposal_contracts, proposal_images, staff
    import statement_email, storefront, stripe_terminal_actions, terminal_print_queue, timeclock, wire_out


GIFT_CARDS_SCHEMA = """CREATE TABLE IF NOT EXISTS gift_cards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE, amount REAL, balance REAL,
    recipient TEXT, purchaser TEXT, notes TEXT,
    status TEXT DEFAULT 'active', source TEXT DEFAULT 'clone', created_at TEXT)"""
GIFT_CARD_REDEMPTIONS_SCHEMA = """CREATE TABLE IF NOT EXISTS gift_card_redemptions (
    request_key TEXT PRIMARY KEY, gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
    amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
    balance_cents INTEGER NOT NULL CHECK(balance_cents >= 0))"""
GIFT_CARD_ISSUES_SCHEMA = """CREATE TABLE IF NOT EXISTS gift_card_issues (
    request_key TEXT PRIMARY KEY, gift_card_id INTEGER NOT NULL REFERENCES gift_cards(id),
    payload_hash TEXT NOT NULL)"""


def ensure_standing_orders(cur):
    cur.execute("""CREATE TABLE IF NOT EXISTS standing_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER,
        customer_name TEXT,
        description TEXT,
        frequency TEXT,
        next_date TEXT,
        price TEXT,
        status TEXT DEFAULT 'active',
        notes TEXT,
        source TEXT DEFAULT 'clone',
        created_at TEXT,
        anchor_day INTEGER CHECK(anchor_day BETWEEN 1 AND 31)
    )""")
    if not any(row[1] == "anchor_day" for row in cur.execute("PRAGMA table_info(standing_orders)")):
        cur.execute("ALTER TABLE standing_orders ADD COLUMN anchor_day INTEGER CHECK(anchor_day BETWEEN 1 AND 31)")

    columns = {row[1] for row in cur.execute("PRAGMA table_info(standing_orders)")}
    for field in ("schedule_config", "schedule_activity"):
        if field not in columns:
            cur.execute(f"ALTER TABLE standing_orders ADD COLUMN {field} TEXT")


def proposal_payments_table(con):
    con.execute("""CREATE TABLE IF NOT EXISTS proposal_payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        proposal_id INTEGER,
        amount REAL,
        method TEXT,
        paid_on TEXT,
        notes TEXT,
        source TEXT DEFAULT 'clone',
        created_at TEXT)""")
    columns = {row["name"] for row in con.execute("PRAGMA table_info(proposal_payments)")}
    for name, definition in {
        "kind": "TEXT NOT NULL DEFAULT 'payment'",
        "applied_to_total": "INTEGER NOT NULL DEFAULT 1 CHECK(applied_to_total IN (0,1))",
        "request_id": "TEXT",
        "check_number": "TEXT",
    }.items():
        if name not in columns:
            con.execute(f"ALTER TABLE proposal_payments ADD COLUMN {name} {definition}")
    con.execute("""CREATE UNIQUE INDEX IF NOT EXISTS proposal_payment_request
                   ON proposal_payments(proposal_id,request_id) WHERE request_id IS NOT NULL""")


def ensure_proposal_items(cur):
    cur.execute("""CREATE TABLE IF NOT EXISTS proposal_sections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        proposal_id INTEGER,
        name TEXT,
        sort INTEGER DEFAULT 0,
        source TEXT DEFAULT 'clone',
        created_at TEXT)""")
    cur.execute("""CREATE TABLE IF NOT EXISTS proposal_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        proposal_id INTEGER,
        section_id INTEGER,
        name TEXT,
        qty REAL DEFAULT 1,
        price REAL DEFAULT 0,
        row_total REAL DEFAULT 0,
        description TEXT,
        sort INTEGER DEFAULT 0,
        source TEXT DEFAULT 'clone',
        created_at TEXT)""")
    if not any(row[1] == "description" for row in cur.execute("PRAGMA table_info(proposal_items)")):
        cur.execute("ALTER TABLE proposal_items ADD COLUMN description TEXT")


def ensure_gallery_images(con):
    con.execute("""CREATE TABLE IF NOT EXISTS gallery_images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        gallery_id INTEGER, name TEXT, path TEXT,
        sort INTEGER DEFAULT 0, source TEXT DEFAULT 'clone', created_at TEXT, backup_data BLOB)""")
    if "backup_data" not in {row[1] for row in con.execute("PRAGMA table_info(gallery_images)")}:
        con.execute("ALTER TABLE gallery_images ADD COLUMN backup_data BLOB")


def initialize(con):
    if __package__:
        from . import store_credit, vendor_billing, order_removal, quick_ticket, inventory_reservations
    else:
        import store_credit
        import vendor_billing
        import order_removal
        import quick_ticket
        import inventory_reservations
    con.execute(proposal_contracts.SCHEMA.read_text())
    con.execute(address_shortcuts.SCHEMA)
    proposal_images.migrate(con)
    proposal_payments_table(con)
    ensure_proposal_items(con)
    ensure_standing_orders(con)
    columns = {row[1] for row in con.execute("PRAGMA table_info(orders)")}
    for column, definition in {
        "is_draft": "INTEGER NOT NULL DEFAULT 0", "design_notes": "TEXT", "photo_refs": "TEXT",
        "house_account_due_date": "TEXT", "estimated_round_trip_miles": "REAL",
        "address_validated": "INTEGER NOT NULL DEFAULT 0", "pickup_time": "TEXT",
        "tax_exempt_id": "TEXT",
        "email_receipt_queued": "INTEGER NOT NULL DEFAULT 0", "credit_memo_note": "TEXT", "sender_phone_home": "TEXT", "sender_phone_cell": "TEXT",
    }.items():
        if column not in columns:
            con.execute(f"ALTER TABLE orders ADD COLUMN {column} {definition}")
    for table, definitions in {
        'catalog': {'stock_status': "TEXT NOT NULL DEFAULT 'untracked'", 'stock_quantity': 'INTEGER', 'disabled': 'INTEGER NOT NULL DEFAULT 0',
                    'recipe': "TEXT NOT NULL DEFAULT ''"},
        'order_items': {'recipe': "TEXT NOT NULL DEFAULT ''"},
        'customers': {'phone_home': 'TEXT', 'phone_cell': 'TEXT', 'attention': 'TEXT', 'billing_custom': 'INTEGER',
                      'tax_exempt': 'INTEGER NOT NULL DEFAULT 0 CHECK(tax_exempt IN (0,1))', 'tax_exempt_id': 'TEXT'},
        'payments': {key: 'INTEGER' for key in ('cash_received_cents', 'cash_tender_cents', 'cash_change_cents')},
        'proposal_payments': {key: 'INTEGER' for key in ('cash_received_cents', 'cash_tender_cents', 'cash_change_cents')},
    }.items():
        existing = {row[1] for row in con.execute(f'PRAGMA table_info({table})')}
        for key, definition in definitions.items():
            if key not in existing:
                con.execute(f'ALTER TABLE {table} ADD COLUMN {key} {definition}')
    staff.migrate(con)
    if __package__:
        from . import order_drafts
    else:
        import order_drafts
    con.execute(order_drafts.SCHEMA)
    con.execute(customer_duplicates.SCHEMA)
    con.execute(customer_duplicates.CONTACT_SCHEMA)
    vendor_billing.migrate(con)
    store_credit.migrate(con)
    if "check_number" not in {row[1] for row in con.execute("PRAGMA table_info(payments)")}:
        con.execute("ALTER TABLE payments ADD COLUMN check_number TEXT")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_orders_location_reference ON orders(
        coalesce(selling_location_id,1), CAST(substr(increment_id,1,11) AS INTEGER) DESC, entity_id DESC)""")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_orders_location_created ON orders(
        coalesce(selling_location_id,1), created_at DESC, entity_id DESC)""")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_orders_reference_sort ON orders(
        CAST(substr(increment_id,1,11) AS INTEGER) DESC, entity_id DESC)""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_orders_reference_lookup ON orders(increment_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_catalog_name_sku ON catalog(name COLLATE NOCASE, sku)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_invoice_collections_order ON invoice_collections(entity_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_invoice_adjustments_order ON invoice_adjustments(entity_id)")
    imported_payments.index_activity(con)
    order_refunds.migrate(con)
    order_removal.migrate(con)
    con.execute(quick_ticket.SCHEMA)
    order_intake.migrate(con)
    order_designers.migrate(con)
    con.execute(payment_types.SCHEMA)
    gateway_attempts.initialize(con)
    stripe_terminal_actions.initialize(con)
    con.execute(gateway_reversals.SCHEMA)
    con.execute(gateway_refunds.SCHEMA)
    cardpointe_sandbox_cleanup.initialize(con)
    cardpointe_test_accounts.initialize(con)
    con.execute(gateway_collection_refunds.SCHEMA)
    con.execute(gateway_collection_refunds.BATCH_SCHEMA)
    con.execute(gateway_recovery_drafts.SCHEMA)
    con.execute(cardpointe_pos_checkout.SCHEMA)
    con.execute(cardpointe_pos_checkout.TICKET_SCHEMA)
    timeclock.migrate(con)
    terminal_print_queue.migrate(con)
    if __package__:
        from . import payment_requests
    else:
        import payment_requests
    payment_requests.migrate(con)
    statement_email.migrate(con)
    storefront.migrate(con)
    inventory_reservations.migrate(con)
    con.execute(GIFT_CARDS_SCHEMA)
    con.execute(GIFT_CARD_REDEMPTIONS_SCHEMA)
    con.execute(GIFT_CARD_ISSUES_SCHEMA)
    customer_email.remove_placeholders(con)
    delivery_log.migrate(con)
    con.execute(f"CREATE INDEX IF NOT EXISTS idx_orders_delivery_day ON orders({delivery_log.DAY_KEY_SQL})")
    con.execute(f"CREATE INDEX IF NOT EXISTS idx_orders_dispatch_status ON orders(lower(trim({delivery_log.STATUS_SQL})))")
    phone_notifications.migrate(con)
    fsn.migrate(con)
    fsn_orders.migrate(con)
    fsn_reference.migrate(con)
    wire_out.migrate(con)
    late_fees.migrate(con)
    ensure_gallery_images(con)


