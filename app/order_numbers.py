"""Keep local order allocation ahead of all stored order references."""


def minimum_next_numbers(db):
    entity_id = db.execute("SELECT COALESCE(MAX(entity_id), 0) FROM orders").fetchone()[0]
    order_number = db.execute(
        "SELECT COALESCE(MAX(CAST(trim(increment_id) AS INTEGER)), 0) FROM orders "
        "WHERE trim(increment_id) GLOB '[0-9]*'"
    ).fetchone()[0]
    return {"entity_id": entity_id + 1, "increment_id": order_number + 1}


def advance_sequences(db):
    """Call inside the same write transaction as the import or order creation."""
    for name, minimum in minimum_next_numbers(db).items():
        advance_sequence(db, name, minimum)
    return dict(db.execute("SELECT name,next FROM seq WHERE name IN ('entity_id', 'increment_id')"))


def advance_sequence(db, name, minimum):
    db.execute(
        "INSERT INTO seq(name,next) VALUES (?,?) ON CONFLICT(name) "
        "DO UPDATE SET next=excluded.next WHERE seq.next IS NULL OR seq.next < excluded.next",
        (name, minimum),
    )


def next_collection_id(db):
    minimum = db.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM invoice_collections").fetchone()[0]
    advance_sequence(db, "invoice_collection_id", minimum)
    return db.execute("SELECT next FROM seq WHERE name='invoice_collection_id'").fetchone()[0]


def record_archived_deletion(db, source_id):
    db.execute("CREATE TABLE IF NOT EXISTS deleted_imported_orders (source_id INTEGER PRIMARY KEY)")
    db.execute("INSERT OR IGNORE INTO deleted_imported_orders VALUES (?)", (source_id,))


def deleted_archived_ids(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='deleted_imported_orders'").fetchone():
        return set()
    return {row[0] for row in db.execute("SELECT source_id FROM deleted_imported_orders")}


def archived_print_id(db, entity_id):
    order = db.execute("SELECT source FROM orders WHERE entity_id=?", (entity_id,)).fetchone()
    if not order or order[0] == "clone":
        return None
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='imported_order_ids'").fetchone():
        mapping = db.execute("SELECT source_id FROM imported_order_ids WHERE entity_id=?", (entity_id,)).fetchone()
        if mapping:
            return mapping[0]
    return entity_id
