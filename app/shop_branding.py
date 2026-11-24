"""Shop settings shared by the generated print views."""

from html import escape

if __package__:
    from . import print_contacts
else:
    import print_contacts


SETTINGS = {
    "shop_name": ("Flower Shop POS", "Shop name", "text"),
    "shop_addr1": ("", "Street address", "text"),
    "shop_addr2": ("", "City, state and ZIP", "text"),
    "shop_phone": ("", "Shop phone", "text"),
    "shop_email": ("", "Shop email", "text"),
    "shop_website": ("", "Shop website", "text"),
}
LOGO_URL = "/api/settings/shop-logo"
LOGO_MAX_BYTES = 512 * 1024


def logo_exists(con):
    return read_logo(con, metadata_only=True) is not None


def read_logo(con, *, metadata_only=False):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shop_print_logo'").fetchone():
        return None
    columns = "mime" if metadata_only else "mime,data"
    return con.execute(f"SELECT {columns} FROM shop_print_logo WHERE id=1").fetchone()


def logo_type(data):
    if len(data) >= 33 and data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        return "image/png"
    if len(data) > 4 and data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        return "image/jpeg"
    if (len(data) >= 20 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
            and data[12:16] in {b"VP8 ", b"VP8L", b"VP8X"}):
        return "image/webp"
    raise ValueError("Choose a PNG, JPEG, or WebP logo.")


def save_logo(con, mime, data):
    con.execute("""CREATE TABLE IF NOT EXISTS shop_print_logo (
        id INTEGER PRIMARY KEY CHECK (id=1), mime TEXT NOT NULL, data BLOB NOT NULL
    )""")
    con.execute("INSERT INTO shop_print_logo (id,mime,data) VALUES (1,?,?) "
                "ON CONFLICT(id) DO UPDATE SET mime=excluded.mime, data=excluded.data", (mime, data))


def shop_name(settings):
    return escape(str(settings.get("shop_name") or SETTINGS["shop_name"][0]))


def logo_markup(settings):
    return f'<img class="shop-logo" src="{LOGO_URL}" alt="">' if settings.get("has_shop_logo") else ""


def imprint(settings, *, include_email=True, website_below_name=False):
    address = print_contacts.postal_lines("\n".join(print_contacts.lines(settings.get("shop_addr1"), settings.get("shop_addr2"))))
    excluded = {"shop_name", "shop_addr1", "shop_addr2"}
    if not include_email:
        excluded.add("shop_email")
    website = ()
    if website_below_name:
        website = print_contacts.lines(settings.get("shop_website"))
        excluded.add("shop_website")
    details = "".join(f"<div>{escape(value)}</div>" for value in print_contacts.lines(
        *website, *address, *(settings.get(key) for key in SETTINGS if key not in excluded)))
    return f"{logo_markup(settings)}<div class=\"shop-name\">{shop_name(settings)}</div>{details}"
