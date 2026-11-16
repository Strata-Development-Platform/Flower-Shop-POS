"""Company-wide designer choices for new orders."""


def migrate(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_designers'").fetchone():
        return
    db.execute("""CREATE TABLE order_designers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        name_key TEXT NOT NULL UNIQUE,
        is_default INTEGER NOT NULL DEFAULT 0 CHECK(is_default IN (0, 1))
    )""")
    db.execute("CREATE UNIQUE INDEX order_designers_default ON order_designers(is_default) WHERE is_default=1")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pos_users'").fetchone():
        for (name,) in db.execute("""SELECT name FROM pos_users WHERE status=1 AND COALESCE(is_driver_only,0)=0
                                     ORDER BY entity_id"""):
            try:
                name = clean_name(name)
            except ValueError:
                continue
            if name.casefold() != "test employee":
                db.execute("INSERT OR IGNORE INTO order_designers(name,name_key) VALUES (?,?)",
                           (name, name.casefold()))


def clean_name(value):
    if isinstance(value, str):
        name = value.strip()
        if 0 < len(name) <= 100 and name.isprintable():
            return name
    raise ValueError("Enter a designer name of up to 100 characters on one line.")


def list_choices(db):
    rows = db.execute("SELECT id,name,is_default FROM order_designers ORDER BY name COLLATE NOCASE,id").fetchall()
    return {"designers": [{"id": row["id"], "name": row["name"]} for row in rows],
            "default_id": next((row["id"] for row in rows if row["is_default"]), None)}


def get(db, designer_id):
    if type(designer_id) is not int or not 0 < designer_id < 2**63:
        return None
    return db.execute("SELECT id,name,is_default FROM order_designers WHERE id=?", (designer_id,)).fetchone()


def save(db, name, designer_id=None):
    name = clean_name(name)
    key = name.casefold()
    existing = db.execute("SELECT id FROM order_designers WHERE name_key=?", (key,)).fetchone()
    if existing and existing["id"] != designer_id:
        raise ValueError("A designer with this name already exists.")
    if designer_id is None:
        designer_id = db.execute("INSERT INTO order_designers(name,name_key) VALUES (?,?)", (name, key)).lastrowid
    else:
        db.execute("UPDATE order_designers SET name=?,name_key=? WHERE id=?", (name, key, designer_id))
    return designer_id, name


def set_default(db, designer_id):
    if designer_id is not None and get(db, designer_id) is None:
        raise ValueError("Choose a designer from the current list.")
    old = db.execute("SELECT id FROM order_designers WHERE is_default=1").fetchone()
    previous = old["id"] if old else None
    if previous != designer_id:
        db.execute("UPDATE order_designers SET is_default=0 WHERE is_default=1")
        if designer_id is not None:
            db.execute("UPDATE order_designers SET is_default=1 WHERE id=?", (designer_id,))
    return previous


def checkout_name(db, body):
    if "designer_id" in body:
        designer_id = body["designer_id"]
        if designer_id is None:
            return None
        row = get(db, designer_id)
        if row is None:
            raise ValueError("The selected designer is no longer available. Choose another designer.")
        return row["name"]
    if "designer" in body:
        return body["designer"]
    row = db.execute("SELECT name FROM order_designers WHERE is_default=1").fetchone()
    return row["name"] if row else None
