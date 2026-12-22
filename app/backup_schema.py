"""Trusted definitions for optional tables restored before first use."""

if __package__:
    from . import proposal_components, payment_requests
    from .customer_duplicates import SCHEMA as CUSTOMER_MERGE_SCHEMA, CONTACT_SCHEMA as CUSTOMER_CONTACT_SCHEMA
    from .store_credit import SCHEMA as STORE_CREDIT_SCHEMA
    from .vendor_billing import VENDORS_SCHEMA, INVOICES_SCHEMA
    from .card_display import IMPORTED_SCHEMA as IMPORTED_ORDER_CARDS_SCHEMA
    from .card_display import SCHEMA as GATEWAY_CARD_DISPLAY_SCHEMA, CLOVER_SCHEMA as CLOVER_CARD_DISPLAY_SCHEMA
    from .gateway_attempts import SCHEMA as GATEWAY_ATTEMPTS_SCHEMA, HISTORY_SCHEMA as CHECKOUT_HISTORY_SCHEMA, RESOLUTION_SCHEMA as CHECKOUT_RESOLUTION_SCHEMA
    from .gateway_reversals import SCHEMA as GATEWAY_REVERSALS_SCHEMA
    from .stripe_terminal_actions import SCHEMA as STRIPE_TEST_READER_ACTIONS_SCHEMA
    from .stripe_terminal_actions import INTENT_SCHEMA as STRIPE_TEST_TERMINAL_INTENTS_SCHEMA
    from .stripe_terminal_actions import CANCEL_SCHEMA as STRIPE_TEST_TERMINAL_CANCELLATIONS_SCHEMA
    from .gateway_refunds import SCHEMA as GATEWAY_REFUNDS_SCHEMA
    from .gateway_collection_refunds import SCHEMA as GATEWAY_COLLECTION_REFUNDS_SCHEMA
    from .payment_details import SCHEMA as PAYMENT_DETAILS_SCHEMA
    from .order_removal import SCHEMA as ORDER_REMOVAL_SCHEMA
    from .quick_ticket import SCHEMA as QUICK_TICKET_SCHEMA
    from .db_schema import GIFT_CARD_ISSUES_SCHEMA, GIFT_CARD_REDEMPTIONS_SCHEMA
    from . import order_drafts, storefront, storefront_payments, stripe_storefront_test, gateway_collection_refunds, gateway_recovery_drafts, cardpointe_test_accounts, cardpointe_pos_checkout, web_order_products
else:
    import proposal_components, payment_requests
    from customer_duplicates import SCHEMA as CUSTOMER_MERGE_SCHEMA, CONTACT_SCHEMA as CUSTOMER_CONTACT_SCHEMA
    from store_credit import SCHEMA as STORE_CREDIT_SCHEMA
    from vendor_billing import VENDORS_SCHEMA, INVOICES_SCHEMA
    from card_display import IMPORTED_SCHEMA as IMPORTED_ORDER_CARDS_SCHEMA
    from card_display import SCHEMA as GATEWAY_CARD_DISPLAY_SCHEMA, CLOVER_SCHEMA as CLOVER_CARD_DISPLAY_SCHEMA
    from gateway_attempts import SCHEMA as GATEWAY_ATTEMPTS_SCHEMA, HISTORY_SCHEMA as CHECKOUT_HISTORY_SCHEMA, RESOLUTION_SCHEMA as CHECKOUT_RESOLUTION_SCHEMA
    from gateway_reversals import SCHEMA as GATEWAY_REVERSALS_SCHEMA
    from stripe_terminal_actions import SCHEMA as STRIPE_TEST_READER_ACTIONS_SCHEMA
    from stripe_terminal_actions import INTENT_SCHEMA as STRIPE_TEST_TERMINAL_INTENTS_SCHEMA
    from stripe_terminal_actions import CANCEL_SCHEMA as STRIPE_TEST_TERMINAL_CANCELLATIONS_SCHEMA
    from gateway_refunds import SCHEMA as GATEWAY_REFUNDS_SCHEMA
    from gateway_collection_refunds import SCHEMA as GATEWAY_COLLECTION_REFUNDS_SCHEMA
    from payment_details import SCHEMA as PAYMENT_DETAILS_SCHEMA
    from order_removal import SCHEMA as ORDER_REMOVAL_SCHEMA
    from quick_ticket import SCHEMA as QUICK_TICKET_SCHEMA
    from db_schema import GIFT_CARD_ISSUES_SCHEMA, GIFT_CARD_REDEMPTIONS_SCHEMA
    import order_drafts, storefront, storefront_payments, stripe_storefront_test, gateway_collection_refunds, gateway_recovery_drafts, cardpointe_test_accounts, cardpointe_pos_checkout, web_order_products

OPTIONAL = {
    "payment_requests": payment_requests.REQUESTS,
    "request_payments": payment_requests.POSTINGS,
    "proposal_components": proposal_components.CATALOG,
    "proposal_item_recipes": proposal_components.RECIPES,
    "order_intake_drafts": order_drafts.SCHEMA,
    'cardpointe_test_accounts': cardpointe_test_accounts.SCHEMA,
    'cardpointe_test_account_orders': cardpointe_test_accounts.ORDER_SCHEMA,
    "storefront_sources": storefront.storefront_marketing.SOURCES,
    "storefront_reviews": storefront.storefront_marketing.REVIEWS,
    "storefront_review_optouts": storefront.storefront_marketing.OPTOUTS,
    "storefront_inquiries": storefront.storefront_visitors.INQUIRIES,
    "storefront_history": storefront.storefront_visitors.HISTORY,
    "storefront": storefront.STATE_SCHEMA,
    "storefront_photos": storefront.PHOTO_SCHEMA,
    "storefront_requests": storefront.storefront_orders.SCHEMA,
    "web_order_decisions": storefront_payments.web_orders.SCHEMA,
    "web_order_product_photos": web_order_products.PHOTO_SCHEMA,
    "storefront_payment_sessions": storefront_payments.SCHEMA,
    "stripe_test_storefront_sessions": stripe_storefront_test.SCHEMA,
    "quick_ticket_entries": QUICK_TICKET_SCHEMA,
    "gift_card_redemptions": GIFT_CARD_REDEMPTIONS_SCHEMA,
    "gift_card_issues": GIFT_CARD_ISSUES_SCHEMA,
    "customer_merge_history": CUSTOMER_MERGE_SCHEMA,
    "customer_contact_versions": CUSTOMER_CONTACT_SCHEMA,
    "vendors": VENDORS_SCHEMA,
    "vendor_invoices": INVOICES_SCHEMA,
    "payment_detail_repairs": PAYMENT_DETAILS_SCHEMA,
    "gateway_payment_attempts": GATEWAY_ATTEMPTS_SCHEMA,
    "gateway_checkout_history": CHECKOUT_HISTORY_SCHEMA,
    "gateway_checkout_resolutions": CHECKOUT_RESOLUTION_SCHEMA,
    "gateway_card_display": GATEWAY_CARD_DISPLAY_SCHEMA,
    "clover_card_display": CLOVER_CARD_DISPLAY_SCHEMA,
    "imported_order_cards": IMPORTED_ORDER_CARDS_SCHEMA,
    "stripe_test_terminal_intents": STRIPE_TEST_TERMINAL_INTENTS_SCHEMA,
    "stripe_test_terminal_cancellations": STRIPE_TEST_TERMINAL_CANCELLATIONS_SCHEMA,
    "stripe_test_reader_actions": STRIPE_TEST_READER_ACTIONS_SCHEMA,
    "gateway_reversals": GATEWAY_REVERSALS_SCHEMA,
    "gateway_refund_intents": GATEWAY_REFUNDS_SCHEMA,
    "gateway_collection_refund_intents": GATEWAY_COLLECTION_REFUNDS_SCHEMA,
    "gateway_collection_void_batches": gateway_collection_refunds.BATCH_SCHEMA,
    "gateway_recovery_drafts": gateway_recovery_drafts.SCHEMA,
    "cardpointe_pos_checkouts": cardpointe_pos_checkout.SCHEMA,
    "order_card_corrections": cardpointe_pos_checkout.TICKET_SCHEMA,
    "store_credit_entries": STORE_CREDIT_SCHEMA,
    "customer_account_links": """CREATE TABLE IF NOT EXISTS customer_account_links (
        customer_id INTEGER PRIMARY KEY REFERENCES customers(customer_id),
        primary_customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
        CHECK (customer_id != primary_customer_id)
    )""",
    "customer_order_links": """CREATE TABLE IF NOT EXISTS customer_order_links (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        customer_id INTEGER NOT NULL REFERENCES customers(customer_id)
    )""",
    "deleted_imported_orders": """CREATE TABLE IF NOT EXISTS deleted_imported_orders (source_id INTEGER PRIMARY KEY)""",
    "imported_late_fee_snapshot": """CREATE TABLE IF NOT EXISTS imported_late_fee_snapshot (
        id INTEGER PRIMARY KEY CHECK (id=1), as_of TEXT NOT NULL
    )""",
    "imported_late_fees": """CREATE TABLE IF NOT EXISTS imported_late_fees (
        customer_id INTEGER NOT NULL REFERENCES customers(customer_id), charge_date TEXT NOT NULL,
        remaining_cents INTEGER NOT NULL CHECK(remaining_cents>0), PRIMARY KEY(customer_id,charge_date)
    )""",
    "imported_order_ids": """CREATE TABLE IF NOT EXISTS imported_order_ids (entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), source_id INTEGER NOT NULL)""",
    "imported_customer_ids": """CREATE TABLE IF NOT EXISTS imported_customer_ids (
        source_id INTEGER PRIMARY KEY, customer_id INTEGER UNIQUE NOT NULL REFERENCES customers(customer_id)
    )""",
    "imported_payment_activity": """CREATE TABLE IF NOT EXISTS imported_payment_activity (
        id INTEGER PRIMARY KEY, source_key TEXT NOT NULL, payment_date TEXT NOT NULL, kind TEXT NOT NULL,
        amount_cents INTEGER NOT NULL, order_reference TEXT NOT NULL, entity_id INTEGER REFERENCES orders(entity_id),
        method TEXT NOT NULL, raw TEXT NOT NULL, requires_review INTEGER NOT NULL
    )""",
    "imported_payment_snapshot": """CREATE TABLE IF NOT EXISTS imported_payment_snapshot (
        id INTEGER PRIMARY KEY CHECK (id=1), from_day TEXT NOT NULL, through_day TEXT NOT NULL,
        source_sha256 TEXT NOT NULL
    )""",
    "invoice_tax_reviews": """CREATE TABLE IF NOT EXISTS invoice_tax_reviews (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        order_reference TEXT NOT NULL,
        business_date TEXT NOT NULL,
        invoice_total_cents INTEGER NOT NULL CHECK (invoice_total_cents >= 0),
        tax_cents INTEGER NOT NULL CHECK (tax_cents BETWEEN 0 AND invoice_total_cents),
        source_sha256 TEXT NOT NULL,
        verified_at TEXT NOT NULL
    )""",
    "order_acknowledgments": """CREATE TABLE IF NOT EXISTS order_acknowledgments (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), text TEXT NOT NULL
    )""",
    "proposal_contracts": """CREATE TABLE IF NOT EXISTS proposal_contracts (
        proposal_id INTEGER PRIMARY KEY REFERENCES proposals(entity_id), snapshot TEXT NOT NULL
    )""",
    "proposal_templates": """CREATE TABLE IF NOT EXISTS proposal_templates (type TEXT PRIMARY KEY, config TEXT NOT NULL)""",
    "receipt_dispatches": """CREATE TABLE IF NOT EXISTS receipt_dispatches (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        status TEXT NOT NULL CHECK (status IN ('pending','sending','sent','uncertain'))
    )""",
    "receivable_reviews": """CREATE TABLE IF NOT EXISTS receivable_reviews (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0),
        evidence TEXT NOT NULL,
        note TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        revision INTEGER NOT NULL
    )""",
    "shop_print_logo": """CREATE TABLE IF NOT EXISTS shop_print_logo (
        id INTEGER PRIMARY KEY CHECK (id=1), mime TEXT NOT NULL, data BLOB NOT NULL
    )""",
}

if __package__:
    from .late_fees import SCHEMA as LATE_FEE_SCHEMA
    from .fsn_reference import SCHEMA as FSN_REFERENCE_SCHEMA
    from .fsn import TOKEN_SCHEMA
    from .dispatch import SCHEMA as DISPATCH_SCHEMA
    from .delivery_log import PAPER_SCHEMA, PAPER_STOP_SCHEMA, POSITION_SCHEMA, REPORT_REMOVAL_SCHEMA
    from .fsn_orders import ORDER_SCHEMA as FSN_ORDERS_SCHEMA, RECEIPT_SCHEMA as FSN_SETTLEMENTS_SCHEMA
    from .order_refunds import REMOVAL_SCHEMA
    from .payroll import SCHEMA as PAYROLL_SCHEMA
    from .timeclock import PUNCH_LOCATION_SCHEMA
    from .wire_out import SCHEMA as WIRE_OUT_SCHEMA
else:
    from late_fees import SCHEMA as LATE_FEE_SCHEMA
    from fsn_reference import SCHEMA as FSN_REFERENCE_SCHEMA
    from fsn import TOKEN_SCHEMA
    from dispatch import SCHEMA as DISPATCH_SCHEMA
    from delivery_log import PAPER_SCHEMA, PAPER_STOP_SCHEMA, POSITION_SCHEMA, REPORT_REMOVAL_SCHEMA
    from fsn_orders import ORDER_SCHEMA as FSN_ORDERS_SCHEMA, RECEIPT_SCHEMA as FSN_SETTLEMENTS_SCHEMA
    from order_refunds import REMOVAL_SCHEMA
    from payroll import SCHEMA as PAYROLL_SCHEMA
    from timeclock import PUNCH_LOCATION_SCHEMA
    from wire_out import SCHEMA as WIRE_OUT_SCHEMA

OPTIONAL.update(DISPATCH_SCHEMA)
OPTIONAL.update(FSN_REFERENCE_SCHEMA)
OPTIONAL.update(ORDER_REMOVAL_SCHEMA)
OPTIONAL.update(PAYROLL_SCHEMA)
OPTIONAL["time_punch_locations"] = PUNCH_LOCATION_SCHEMA

OPTIONAL["refunded_order_removals"] = REMOVAL_SCHEMA
OPTIONAL["delivery_log_paper"] = PAPER_SCHEMA
OPTIONAL["delivery_log_paper_stops"] = PAPER_STOP_SCHEMA
OPTIONAL["delivery_log_delivery_locations"] = POSITION_SCHEMA
OPTIONAL["delivery_log_report_removals"] = REPORT_REMOVAL_SCHEMA
OPTIONAL["fsn_orders"] = FSN_ORDERS_SCHEMA
OPTIONAL["fsn_settlements"] = FSN_SETTLEMENTS_SCHEMA
OPTIONAL["fsn_tokens"] = TOKEN_SCHEMA
OPTIONAL["wire_out_orders"] = WIRE_OUT_SCHEMA

OPTIONAL.update(LATE_FEE_SCHEMA)

if __package__:
    from . import inventory_reservations
else:
    import inventory_reservations
OPTIONAL["inventory_reservations"] = inventory_reservations.SCHEMA
OPTIONAL["inventory_reservation_lines"] = inventory_reservations.LINES
OPTIONAL["inventory_consumed_items"] = inventory_reservations.CONSUMED

