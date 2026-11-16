"""Remove placeholder addresses from customer contact data."""

PLACEHOLDER_SUFFIX = "@placeholder.example.invalid"


def is_placeholder(value):
    return isinstance(value, str) and value.strip().casefold().endswith(PLACEHOLDER_SUFFIX)


def without_placeholder(value):
    return None if is_placeholder(value) else value


def remove_placeholders(db):
    fields = {
        "customers": ("email",),
        "orders": ("customer_email", "guest_email_key", "sender_email", "recipient_email"),
        "search": ("email",),
    }
    for table, columns in fields.items():
        for column in columns:
            db.execute(f"UPDATE {table} SET {column}=NULL WHERE lower(trim({column}, char(9,10,13,32))) LIKE ?",
                       ("%" + PLACEHOLDER_SUFFIX,))
