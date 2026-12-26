"""Publish a florist's website from an explicitly selected set of POS data."""
import base64
from contextlib import closing
from functools import lru_cache
from io import BytesIO
import hashlib
import json
import os
import re
import sqlite3
import sys
import unicodedata
from uuid import uuid4
from urllib.parse import urlsplit

from PIL import Image
from fastapi import BackgroundTasks, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import storefront_banners, storefront_indexnow, storefront_schedule, storefront_marketing, storefront_themes
    from . import financials, proposal_images, staff, storefront_orders, storefront_pages, storefront_visitors
    from .request_payloads import bounded_body, json_object
else:
    import storefront_banners, storefront_indexnow, storefront_schedule, storefront_marketing, storefront_themes
    import financials, proposal_images, staff, storefront_orders, storefront_pages, storefront_visitors
    from request_payloads import bounded_body, json_object


STATE_SCHEMA = """CREATE TABLE IF NOT EXISTS storefront (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL,
    draft TEXT NOT NULL, published TEXT, published_at TEXT)"""
PHOTO_SCHEMA = """CREATE TABLE IF NOT EXISTS storefront_photos (
    name TEXT PRIMARY KEY, mime TEXT NOT NULL, data BLOB NOT NULL,
    created_at TEXT NOT NULL)"""
PHOTO = re.compile(r"[a-f0-9]{32}\.(?:jpg|png|webp)")
EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PATH = re.compile(r"/[a-zA-Z0-9_-]+(?:[./][a-zA-Z0-9_-]+)*/?")
AVAILABILITY = {"call": "Confirm availability", "call-only": "Call only", "available": "Available", "sold-out": "Sold out"}
MAX_DOCUMENT = 8 * 1024 * 1024
MAX_PHOTOS = 512 * 1024 * 1024
CHECKOUT_ADDONS_VERSION = 1
ACTIVATION_KEY = "storefront_live"
POS_PATHS = {"pos", "api", "static", "register", "login", "logout", "password",
             "setup", "print", "delivery-log", "timeclock", "pos-sw.js", "demo"}
POS_QUERY = {"register-ticket", "register-workflow", "notification"}

SHOP_FIELDS = {
    "footer_brand_title": 100, "footer_social": 10, "footer_credit": 10,
    **{f"footer_{key}_{n}": limit for n in range(1, 11) for key, limit in (("label", 60), ("link", 300))},
    "footer_payments": 180, "newsletter_text": 220, "newsletter_mode": 12,
    "footer_hours_title": 50, "footer_links_title": 50, "footer_news_title": 50,
    "heritage_layout": 16, "bloom_heading": 120, "bloom_button": 50, "bloom_target": 300,
    "bloom_image": 16, "bloom_focus": 16, "bloom_palette": 16,
    **{f"bloom_{key}_{n}": limit for n in range(1, 9) for key, limit in (("label", 60), ("link", 300))},
    **{f"bloom_tile_{n}": 300 for n in range(1, 5)},
    **{f"bloom_section_{n}": 20 for n in range(1, 6)},
    **{f"bloom_{key}_title": 100 for key in ("collections", "selection", "story", "visit")},
    "local_intro": 240, "local_links": 1000,
    "name": 100, "headline": 120, "intro": 2000, "announcement": 200, "phone": 40, "email": 254,
    "about": 7000, "delivery": 7000, "substitutions": 7000, "returns": 7000, "privacy": 7000,
    "seo_title": 120, "seo_description": 300, "photo_alt": 220,
}
ENTRY_FIELDS = {
    "locations": {"photo_alt": 220, "delivery_slug": 120, "weekly_hours": 240, "name": 100, "address": 200, "city": 100, "region": 80, "zip": 16, "phone": 40,
                  "hours": 600, "special_hours": 600, "description": 3000},
    "areas": {"questions": 2400, "local_links": 1000, "name": 100, "region": 80, "zips": 250, "description": 4000},
    "collections": {"name": 100, "description": 4000, "parent": 100, "photo_alt": 220},
    "pages": {"local_links": 1000, "title": 120, "description": 10000, "photo_alt": 220, "link_label": 80},
    "products": {"title": 160, "description": 5000, "photo_alt": 220, "collection": 100, "additional_collections": 2000, "addon_skus": 2000, "addon_label": 80, "addon_group": 80, "subtitle": 120},
}
LIMITS = {"locations": 20, "areas": 250, "collections": 250, "pages": 40, "products": 3000, "redirects": 3000}


def migrate(db):
    db.execute(STATE_SCHEMA)
    db.execute(PHOTO_SCHEMA)
    # Derived metadata can be rebuilt after a restore. Keep existing photo backups compatible.
    db.execute("""CREATE TABLE IF NOT EXISTS storefront_image_sizes (
        name TEXT PRIMARY KEY, width INTEGER NOT NULL, height INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS storefront_page_history (
        path TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, modified TEXT)""")
    backfill_image_sizes(db)
    storefront_orders.migrate(db)
    storefront_visitors.migrate(db)


def clean_text(source, key, limit):
    value = source.get(key, "")
    if not isinstance(value, str) or len(value) > limit or "\0" in value:
        raise ValueError(f"Check {key.replace('_', ' ')}. Use up to {limit} characters.")
    return value.strip()


def https_url(source, key, *, website=False):
    value = clean_text(source, key, 1500)
    if not value:
        return ""
    # urlsplit strips certain controls before parsing. Reject them in the input.
    if not value.isascii() or any(character.isspace() or ord(character) < 32 for character in value) or "\\" in value:
        raise ValueError(f"Enter a valid HTTPS address for {key.replace('_', ' ')}.")
    try:
        url = urlsplit(value)
        valid = (url.scheme == "https" and url.hostname and "." in url.hostname and not url.username
                 and not url.password and url.port in (None, 443)
                 and (not website or (not url.query and not url.fragment and url.path in ("", "/"))))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"Enter a valid HTTPS address for {key.replace('_', ' ')}.")
    return "https://" + url.hostname if website else value


def hosted_origin():
    """Optional trusted per-installation origin. Never derive canonical URLs from Host."""
    return https_url({"website_url": os.getenv("POS_STOREFRONT_ORIGIN", "")}, "website_url", website=True)


def public_destination(route, data):
    """Resolve legacy and slash-less links against published routes only."""
    pages = storefront_pages.routes(data)
    if route in pages or route in {"/sitemap.xml", "/robots.txt"}:
        return route
    old_path = "/" + route.lstrip("/")
    target = next((row["new"] for row in data["redirects"] if row["old"] == old_path), route + "/")
    if target in pages:
        return target
    return None


def slugify(value):
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")[:72].rstrip("-")


def unique_slug(source, name, used, fallback):
    supplied = clean_text(source, "slug", 90)
    if supplied and not SLUG.fullmatch(supplied):
        raise ValueError(f"Use lowercase words separated by hyphens for the page link for {name}.")
    if supplied and supplied in used:
        raise ValueError(f"The page link for {name} is already in use.")
    root = supplied or slugify(name) or fallback
    result = root
    count = 2
    while result in used:
        result = f"{root}-{count}"
        count += 1
    used.add(result)
    return result


def photo(source, field="photo"):
    name = clean_text(source, field, 40)
    if name and not PHOTO.fullmatch(name):
        raise ValueError("Choose an uploaded website photo.")
    return name


def banner_overrides(source):
    slots = source.get("banners", {})
    if not isinstance(slots, dict) or len(slots) > storefront_banners.MAX_SLOTS:
        raise ValueError("Check the seasonal banner list.")
    result = {}
    for key, row in slots.items():
        if not storefront_banners.valid_key(key) or not isinstance(row, dict):
            raise ValueError("Check the seasonal banner.")
        name = photo(row)
        focus = row.get("focus", "center")
        skip = row.get("skip", False)
        if focus not in storefront_banners.FOCUS or type(skip) is not bool or (skip and key in storefront_banners.SEASONS):
            raise ValueError("Check the seasonal banner options.")
        if name or skip:
            result[key] = {"photo": name, "photo_alt": clean_text(row, "photo_alt", 220) if name else "",
                           "focus": focus if name else "center", "skip": skip}
    return result


def rows(source, key, limit):
    items = source.get(key, [])
    if not isinstance(items, list) or len(items) > limit or any(not isinstance(item, dict) for item in items):
        raise ValueError(f"Use up to {limit} entries in {key}.")
    return items


def catalog_product(db, source):
    fn_id, sku = (clean_text(source, field, 240) for field in ("fn_id", "sku"))
    if fn_id:
        result = db.execute("SELECT rowid AS id,fn_id,sku,name,price,cost,category,stock_status,stock_quantity,disabled,recipe FROM catalog WHERE fn_id=? LIMIT 2", (fn_id,)).fetchall()
        if len(result) == 1:
            return result[0]
    if not sku:
        return None
    return db.execute("""SELECT rowid AS id,fn_id,sku,name,price,cost,category,stock_status,stock_quantity,disabled,recipe FROM catalog
        WHERE sku=? AND coalesce(fn_id,'')=?""", (sku, fn_id)).fetchone()


def gallery_rows(item):
    gallery = []
    for picture in rows(item, "gallery", 120):
        name = photo(picture)
        if name:
            gallery.append({"photo": name, "photo_alt": clean_text(picture, "photo_alt", 220),
                            "caption": clean_text(picture, "caption", 600)})
    return gallery


def formatted_field(source, result, key, limit):
    name = key + "_html"
    raw = clean_text(source, name, 80000)
    if not raw:
        return
    html, plain = storefront_pages.storefront_rich.clean(raw)
    if len(plain) > limit or len(html) > 80000:
        raise ValueError(f"Shorten {key} to {limit} characters or simplify its formatting.")
    result[key] = plain
    if plain:
        result[name] = html


def normalize(db, data, *, previous=None):
    version = data.get("checkout_addons_version", CHECKOUT_ADDONS_VERSION)
    if type(version) is not int or version != CHECKOUT_ADDONS_VERSION:
        raise ValueError("Check the checkout add-on settings.")
    checkout_defaults = {(item.get("sku", ""), item.get("fn_id", "")): item.get("checkout_addon", False)
                         for item in (previous or {}).get("products", [])}
    source = data.get("shop", {})
    if not isinstance(source, dict):
        raise ValueError("Enter the shop information.")
    shop = {key: clean_text(source, key, limit) for key, limit in SHOP_FIELDS.items()}
    for key in ("about", "delivery", "substitutions", "returns", "privacy"):
        formatted_field(source, shop, key, SHOP_FIELDS[key])
    shop['featured_order'] = clean_text(source, 'featured_order', 10) or 'manual'
    if shop['featured_order'] not in ('manual', 'random'):
        raise ValueError('Choose a front page product order.')
    for key in ("website_url", "order_url", "instagram", "facebook", "pinterest"):
        shop[key] = https_url(source, key, website=(key == "website_url"))
    for key in storefront_visitors.FLAGS:
        shop[key] = source.get(key, False)
        if type(shop[key]) is not bool:
            raise ValueError("Check the website contact and order history settings.")
    if type(source.get("hide_sold_out", False)) is not bool:
        raise ValueError("Check the sold-out product display setting.")
    if source.get("hide_sold_out"):
        shop["hide_sold_out"] = True
    if shop["inquiry_notices"]:
        storefront_visitors.email_of(shop)
    for flag in ("review_email", "review_sms", "review_qr", "campaign_tracking"):
        if type(source.get(flag, False)) is not bool:
            raise ValueError("Check the marketing options.")
        if source.get(flag):
            shop[flag] = True
    delay = clean_text(source, "review_delay", 3) or "24"
    if not re.fullmatch("[0-9]{1,3}", delay) or not 1 <= int(delay) <= 168:
        raise ValueError("Choose a review delay between 1 and 168 hours.")
    shop["review_delay"] = delay
    shop["portfolio_url"] = https_url(source, "portfolio_url")
    shop["gallery"] = gallery_rows(source)
    shop["photo"] = photo(source)
    shop["logo"] = photo(source, "logo")
    if banners := banner_overrides(source):
        shop["banners"] = banners
    result = {"shop": shop, "checkout_addons_version": CHECKOUT_ADDONS_VERSION}
    for section, fields in ENTRY_FIELDS.items():
        result[section] = []
        used = set()
        selected = set()
        for item in rows(data, section, LIMITS[section]):
            entry = {key: clean_text(item, key, limit) for key, limit in fields.items()}
            entry.update(seo_title=clean_text(item, "seo_title", 120),
                         seo_description=clean_text(item, "seo_description", 300))
            if section == "products":
                additional = [name.strip() for name in entry["additional_collections"].splitlines() if name.strip()]
                if len(additional) > 20 or any(len(name) > 100 for name in additional):
                    raise ValueError("Use up to 20 additional collections, each with a name of at most 100 characters.")
                entry["additional_collections"] = "\n".join(dict.fromkeys(additional))
                addons = [sku.strip() for sku in entry["addon_skus"].splitlines() if sku.strip()]
                if len(addons) > 20 or any(len(sku) > 120 for sku in addons) or len({sku.casefold() for sku in addons}) != len(addons):
                    raise ValueError("Use up to 20 different add-on SKUs, one per line.")
                entry["addon_skus"] = "\n".join(addons)
                sku, fn_id = (clean_text(item, key, 240) for key in ("sku", "fn_id"))
                if not (sku or fn_id) or (sku, fn_id) in selected:
                    raise ValueError("Choose each product from the POS catalog once.")
                selected.add((sku, fn_id))
                entry.update(sku=sku, fn_id=fn_id)
                choice = catalog_product(db, item)
                name = entry["title"] or (choice["name"] if choice else None) or sku or "Product"
                availability = clean_text(item, "availability", 20) or "call"
                if availability not in AVAILABILITY:
                    raise ValueError(f"Choose an availability for {name}.")
                for flag in ("listed", "featured"):
                    value = item.get(flag, flag == "listed")
                    if type(value) is not bool:
                        raise ValueError(f"Check the website display settings for {name}.")
                    entry[flag] = value
                entry["checkout_addon"] = item.get("checkout_addon", checkout_defaults.get((sku, fn_id), False))
                if type(entry["checkout_addon"]) is not bool:
                    raise ValueError(f"Check the checkout add-on setting for {name}.")
                entry.update(availability=availability, order_url=https_url(item, "order_url"))
                position = item.get("featured_position", "")
                if not isinstance(position, str) or (position and (not position.isascii() or not position.isdigit() or len(position) > 6)):
                    raise ValueError(f"Enter a whole number for the homepage position of {name}.")
                entry["featured_position"] = position
                sequence = item.get('featured_sequence', '')
                if not isinstance(sequence, str) or (sequence and (not sequence.isascii() or not sequence.isdigit() or len(sequence) > 6)):
                    raise ValueError(f'Check the homepage ordering for {name}.')
                entry['featured_sequence'] = sequence
                entry["gallery"] = gallery_rows(item)
                entry["sizes"] = []
                for size in rows(item, "sizes", 12):
                    label = clean_text(size, "name", 80)
                    cents = financials.cents(clean_text(size, "price", 20))
                    if not label or cents is None or not 0 <= cents <= 100_000_000:
                        raise ValueError(f"Enter a name and valid price for each size of {name}.")
                    pictured = size.get("pictured", False)
                    if type(pictured) is not bool or (pictured and any(s.get("pictured") for s in entry["sizes"])):
                        raise ValueError(f"Select only one pictured size for {name}.")
                    entry["sizes"].append({"name": label, "price": f"{cents // 100}.{cents % 100:02d}",
                                           **({"pictured": True} if pictured else {})})
            else:
                name = entry.get("name") or entry.get("title")
                if not name:
                    raise ValueError(f"Enter a name for each entry in {section}.")
                if section == "collections":
                    identity = clean_text(item, 'id', 80) or uuid4().hex
                    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', identity) or identity in selected:
                        raise ValueError('Use a different category identity for each category.')
                    selected.add(identity)
                    entry['id'] = identity
                    entry['parent_id'] = clean_text(item, 'parent_id', 80)
                    entry['enabled'] = item.get('enabled', True)
                    if type(entry['enabled']) is not bool:
                        raise ValueError('Choose whether each category is shown on the website.')
                if section == "pages":
                    formatted_field(item, entry, "description", fields["description"])
                    entry["link_url"] = https_url(item, "link_url")
                    entry["gallery"] = gallery_rows(item)
                    entry["consultation_link"] = item.get("consultation_link", False)
                    if type(entry["consultation_link"]) is not bool:
                        raise ValueError("Check the consultation link setting.")
                if section == "areas":
                    entry["kind"] = clean_text(item, "kind", 12) or "town"
                    if entry["kind"] not in ("town", "facility", "zip"):
                        raise ValueError("Choose a delivery area type.")
                    entry["collection_id"] = clean_text(item, "collection_id", 80)
                if section == "locations":
                    entry["gallery"] = gallery_rows(item)
                    entry["profile_url"] = https_url(item, "profile_url")
                    entry["review_url"] = https_url(item, "review_url")
                    entry["review_store"] = clean_text(item, "review_store", 16)
                    if entry["review_url"] and not storefront_marketing.review_url(entry["review_url"]):
                        raise ValueError("Use the Google review link from your Business Profile.")
                    if entry["review_store"]:
                        store = entry["review_store"]
                        if not re.fullmatch("[1-9][0-9]{0,14}", store) or store in selected or not db.execute(
                                "SELECT 1 FROM locations WHERE id=? AND active=1", (store,)).fetchone():
                            raise ValueError("Choose a distinct active POS location for each review link.")
                        selected.add(store)
                    if entry["weekly_hours"]:
                        storefront_pages.weekly_hours(entry["weekly_hours"])
                    entry["map_mode"] = clean_text(item, "map_mode", 12)
                    entry["map_query"] = clean_text(item, "map_query", 240)
                    entry["map_zoom"] = clean_text(item, "map_zoom", 2)
                    if entry["map_mode"] not in ("", "store", "off") or entry["map_zoom"] not in ("", "12", "14", "16", "18"):
                        raise ValueError("Choose a map display and zoom level.")
                    entry["directions_url"] = https_url(item, "directions_url")
            if "photo_alt" in fields:
                entry["photo"] = photo(item)
            entry["slug"] = unique_slug(item, name, used, section.rstrip("s"))
            result[section].append(entry)
    towns = {a["slug"] for a in result["areas"] if a["kind"] == "town"}
    for place in result["locations"]:
        if place["delivery_slug"] and place["delivery_slug"] not in towns:
            raise ValueError("Choose a current delivery town for " + place["name"] + ".")
    for row in (shop, *result["areas"], *result["pages"]):
        for line in row["local_links"].splitlines():
            label, _, destination = line.partition("|")
            if not label.strip() or not PATH.fullmatch(destination.strip()):
                raise ValueError("Use one link per line with a label | /website-path/.")
        for line in row.get("questions", "").splitlines():
            q, _, answer = line.partition("|")
            if not q.strip() or not answer.strip():
                raise ValueError("Enter one question | answer per line.")
    result["addon_groups"] = []
    group_names = set()
    for group in rows(data, "addon_groups", 40):
        name = clean_text(group, "name", 80)
        skus = [sku.strip() for sku in clean_text(group, "addon_skus", 2000).splitlines() if sku.strip()]
        if not name or name.casefold() in group_names:
            raise ValueError("Give every add-on group a different name.")
        if len(skus) > 20 or any(len(sku) > 120 for sku in skus) or len({sku.casefold() for sku in skus}) != len(skus):
            raise ValueError("Use up to 20 different products in each add-on group.")
        group_names.add(name.casefold())
        result["addon_groups"].append({"name": name, "addon_skus": "\n".join(skus)})
    for item in result["products"]:
        if item["addon_group"] and item["addon_group"].casefold() not in group_names:
            raise ValueError("Choose an existing add-on group.")
    categories = {row['id']: row for row in result['collections']}
    names = {}
    for row in result['collections']:
        names.setdefault(row['name'].casefold(), []).append(row['id'])
    for row in result['collections']:
        if not row['parent_id'] and row['parent']:
            matches = names.get(row['parent'].casefold(), [])
            if len(matches) != 1:
                raise ValueError('Choose an unambiguous parent category.')
            row['parent_id'] = matches[0]
        if row['parent_id']:
            if row['parent_id'] not in categories:
                raise ValueError('Choose an existing parent category.')
            row['parent'] = categories[row['parent_id']]['name']
        else:
            row['parent'] = ''
    parents = {row['id']: row['parent_id'] for row in result['collections']}
    for name in parents:
        path = set()
        current = name
        while current:
            if current in path:
                raise ValueError("Collections cannot contain themselves or form a cycle.")
            if current not in parents:
                raise ValueError("Choose an existing parent collection.")
            path.add(current)
            current = parents[current]
    for product, original in zip(result['products'], data.get('products', [])):
        ids = original.get('category_ids')
        if ids is not None:
            if not isinstance(ids, list) or len(ids) > 100 or any(not isinstance(v, str) or v not in categories for v in ids) or len(set(ids)) != len(ids):
                raise ValueError('Choose existing categories for each product.')
            product['category_ids'] = ids
        else:
            for value in [product['collection'], *product['additional_collections'].splitlines()]:
                if value and len(names.get(value.casefold(), [])) > 1:
                    raise ValueError('Select the specific category for products with duplicate category names.')
    result["redirects"] = []
    seen = set()
    for row in rows(data, "redirects", LIMITS["redirects"]):
        old = clean_text(row, "old", 200)
        new = clean_text(row, "new", 200)
        if not PATH.fullmatch(old) or not (new == "/" or PATH.fullmatch(new)) or old in seen:
            raise ValueError("Enter two different website paths beginning with / for each old link. Use each old link once.")
        seen.add(old)
        result["redirects"].append({"old": old, "new": new})
    images = photo_names(result)
    if images:
        # Large catalogs can exceed SQLite's parameter limit. Only read the name index.
        available = {row[0] for row in db.execute("SELECT name FROM storefront_photos")}
        if not images <= available:
            raise ValueError("A website photo is missing. Upload it again or remove it from the draft.")
    return result


def photo_names(data):
    names = {entry["photo"] for entry in (data["shop"], *data["products"], *data["pages"], *data.get("collections", []), *data.get("locations", [])) if entry.get("photo")}
    names.update(picture["photo"] for page in (data["shop"], *data["pages"], *data["products"], *data.get("locations", [])) for picture in page.get("gallery", [])
                 if picture.get("photo"))
    if data["shop"].get("logo"):
        names.add(data["shop"]["logo"])
    names.update(row["photo"] for row in data["shop"].get("banners", {}).values() if row.get("photo"))
    return names


def serialized(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def catalog_changed(db, old, product):
    """Synchronize explicitly linked products without publishing website draft edits."""
    row = db.execute("SELECT revision,draft,published FROM storefront WHERE id=1").fetchone()
    if not row or not old["sku"]:
        return
    previous, current = old["sku"], product["sku"]
    draft = initialize_checkout_addons(json.loads(row["draft"]), db=db, catalog_before=[old])
    changed = False
    for item in draft.get("products", []):
        if item.get("sku") == previous and item.get("fn_id", "") == (old["fn_id"] or ""):
            item["sku"] = current
            changed = True
    if previous != current:
        for item in [*draft.get("products", []), *draft.get("addon_groups", [])]:
            skus = item.get("addon_skus", "").splitlines()
            updated = [current if sku.casefold() == previous.casefold() else sku for sku in skus]
            if updated != skus:
                item["addon_skus"] = "\n".join(updated)
                changed = True
    published = initialize_checkout_addons(json.loads(row["published"])) if row["published"] else None
    if published:
        for item in published.get("products", []):
            if item.get("sku") != previous:
                continue
            item["sku"] = current
            item["price_cents"] = financials.cents(product["price"])
            if product.get("disabled") or product.get("stock_status") == "out-of-stock" or product.get("stock_quantity") == 0:
                if item.get("availability") != "sold-out":
                    item["catalog_previous_availability"] = item["availability"]
                    item["availability"] = "sold-out"
            elif "catalog_previous_availability" in item:
                item["availability"] = item.pop("catalog_previous_availability")
            if item.get("title") == old["name"]:
                item["title"] = product["name"]
            changed = True
    if changed:
        db.execute("UPDATE storefront SET revision=revision+1,draft=?,published=? WHERE id=1",
                   (serialized(draft), serialized(published) if published else None))


def catalog_removed(db, products):
    row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
    if not row or not row["published"]:
        return
    published = json.loads(row["published"])
    removed = {product["sku"] for product in products if product["sku"]}
    changed = False
    for item in published.get("products", []):
        if item.get("sku") in removed:
            if item.get("availability") != "sold-out" or "catalog_previous_availability" in item:
                item["availability"] = "sold-out"
                item.pop("catalog_previous_availability", None)
                changed = True
    if changed:
        db.execute("UPDATE storefront SET revision=revision+1,published=? WHERE id=1", (serialized(published),))


def initialize_checkout_addons(data, *, db=None, catalog_before=()):
    """Convert saved legacy selections to checkboxes once, without changing storage.

    Public snapshots supply their own data and no database. The version marker
    prevents later category or suggestion edits from selecting checkout extras.
    """
    legacy = "checkout_addons_version" not in data
    if not legacy and (type(data["checkout_addons_version"]) is not int
                       or data["checkout_addons_version"] != CHECKOUT_ADDONS_VERSION):
        raise ValueError("Check the checkout add-on settings.")
    products = [dict(item) for item in data.get("products", [])]
    if legacy:
        previous = {(row["sku"] or "", row["fn_id"] or ""): row for row in catalog_before}
        collections = list(data.get("collections", []))
        known = {row["name"].casefold() for row in collections}
        memberships = []
        for item in products:
            member = item
            if "category_ids" not in item:
                # Old snapshots filled an empty collection from the POS catalog
                # and created missing collections before resolving add-ons.
                if db is not None and not item.get("collection"):
                    key = (item.get("sku", ""), item.get("fn_id", ""))
                    row = previous[key] if key in previous else catalog_product(db, item)
                    if row is not None:
                        member = {**item, "collection": row["category"] or ""}
                for name in [member.get("collection", ""), *member.get("additional_collections", "").splitlines()]:
                    if name and name.casefold() not in known:
                        known.add(name.casefold())
                        collections.append({"name": name})
            memberships.append(member)
        names = {"addon", "addons", "websiteaddon", "websiteaddons"}
        categories = {storefront_pages.category_key(row) for row in collections if any(
            re.sub(r"[^a-z0-9]", "", row.get(key, "").casefold()) in names for key in ("name", "slug"))}
        category_memberships = storefront_pages.category_memberships(collections)
        sources = [item for item in products if item.get("listed", True)]
        assigned = set(data.get("checkout_addon_products", []))
        assigned.update(slug for item in sources for slug in item.get("addon_products", []))
        skus = {sku.strip().casefold() for source in [*data.get("addon_groups", []), *sources]
                for sku in source.get("addon_skus", "").splitlines() if sku.strip()}
        for item, member in zip(products, memberships):
            if "checkout_addon" not in item:
                item["checkout_addon"] = (item.get("slug") in assigned
                    or item.get("sku", "").casefold() in skus
                    or bool(categories.intersection(category_memberships(member))))
    for item in products:
        item.setdefault("checkout_addon", False)
    return {**data, "products": products, "checkout_addons_version": CHECKOUT_ADDONS_VERSION}


def state(db, pos):
    row = db.execute("SELECT * FROM storefront WHERE id=1").fetchone()
    if row:
        return row["revision"], initialize_checkout_addons(json.loads(row["draft"]), db=db), row["published"], row["published_at"]
    return 0, normalize(db, {"shop": {"name": pos.read_settings(db).get("shop_name") or ""}}), None, None


def add_catalog_details(db, products):
    """Attach the existing product details to POS records without making a second copy."""
    row = db.execute("SELECT draft FROM storefront WHERE id=1").fetchone()
    if not row:
        return products
    draft = initialize_checkout_addons(json.loads(row["draft"]), db=db)
    details = {}
    for item in draft.get("products", []):
        key = (item.get("sku") or "", item.get("fn_id") or "")
        if key in details:
            details[key] = None  # Never associate ambiguous records.
        else:
            details[key] = item
    categories = {item.get("id"): item.get("name", "") for item in draft.get("collections", [])}
    for product in products:
        item = details.get((product.get("sku") or "", product.get("fn_id") or ""))
        if item is None:
            continue
        product["details"] = {key: item.get(key) for key in
            ("title", "description", "photo", "photo_alt", "sizes", "category_ids", "listed", "featured", "checkout_addon")}
        if "category_ids" in item:
            names = [categories[key] for key in item["category_ids"] if key in categories]
        else:
            names = [item.get("collection") or product.get("category") or "",
                     *item.get("additional_collections", "").splitlines()]
        product["details"]["categories"] = list(dict.fromkeys(name for name in names if name))
    return products


def catalog_labels(db, draft):
    labels = []
    for item in draft["products"]:
        row = catalog_product(db, item)
        labels.append(None if row is None else {"id": row["id"], "fn_id": row["fn_id"], "name": row["name"], "price": financials.cents(row["price"]), "sku": row["sku"],
            "raw_price": row["price"], "cost": row["cost"], "category": row["category"],
            "disabled": bool(row["disabled"]), "stock_status": row["stock_status"],
            "stock_quantity": row["stock_quantity"], "recipe": row["recipe"]})
    return labels


def snapshot(db, draft, *, publish=False):
    draft = initialize_checkout_addons(draft, db=db)
    shop = draft["shop"]
    origin = hosted_origin() if publish else ""
    if origin and shop["website_url"] != origin:
        raise ValueError("Use the verified hosting address " + origin + " before publishing.")
    if publish and (not shop["name"] or not shop["website_url"]):
        raise ValueError("Add the shop name and public website address before publishing.")
    if publish and not (shop["phone"] or shop["email"] or shop["order_url"]):
        raise ValueError("Add a public phone number, email address, or online ordering link before publishing.")
    result = {**draft, "shop": {**shop, "name": shop["name"] or "Flower shop preview"}, "products": []}
    categories = {row.get('id'): row for row in draft['collections'] if row.get('id')}
    def visible(row):
        current = row
        seen = set()
        while current:
            if current.get('enabled', True) is False:
                return False
            parent = current.get('parent_id')
            if not parent:
                return True
            if parent in seen or parent not in categories:
                return False
            seen.add(parent)
            current = categories[parent]
        return True
    seen = set()
    for item in draft["products"]:
        if not item["listed"]:
            continue
        row = catalog_product(db, item)
        if row is None:
            if publish:
                raise ValueError(f"The catalog item {item['sku'] or item['title']} is missing. Hide it or select a replacement.")
            continue
        identity = (row["sku"], row["fn_id"])
        if identity in seen:
            raise ValueError("A POS product is listed twice. Remove the duplicate before publishing.")
        seen.add(identity)
        cents = financials.cents(row["price"])
        if cents is None or not 0 <= cents <= 100_000_000:
            cents = None
        public = {key: value for key, value in item.items() if key not in {"fn_id", "sku", "listed"}}
        if (row["disabled"] or row["stock_status"] == "out-of-stock" or row["stock_quantity"] == 0) and public["availability"] != "sold-out":
            public["catalog_previous_availability"] = public["availability"]
            public["availability"] = "sold-out"
        if 'category_ids' not in item and not item['collection'] and row['category']:
            if sum(c['name'].casefold() == row['category'].casefold() for c in draft['collections']) > 1:
                raise ValueError('Select the specific category for products with duplicate category names.')
        result["products"].append({**public, "sku": row["sku"] or "",
            "title": item["title"] or row["name"] or row["sku"] or "Arrangement", "price_cents": cents,
            "collection": item["collection"] or (row["category"] or "")})
    known = {row["name"].casefold() for row in draft["collections"]}
    by_sku = {row["sku"].casefold(): row for row in result["products"] if row["sku"]}
    groups = {row["name"].casefold(): row for row in result.pop("addon_groups", [])}
    for item in result["products"]:
        selected = []
        group = groups.get(item.get("addon_group", "").casefold())
        if group and not item.get("addon_label"):
            item["addon_label"] = group["name"]
        skus = (group["addon_skus"].splitlines() if group else []) + item.get("addon_skus", "").splitlines()
        for sku in skus:
            addon = by_sku.get(sku.casefold())
            if not addon or addon is item or addon["price_cents"] is None or addon["order_url"]:
                if publish:
                    raise ValueError(f"Add-on {sku} for {item['title']} must be another listed product with a price and no external order link.")
                continue
            if addon["slug"] not in selected:
                selected.append(addon["slug"])
        item["addon_products"] = selected
        item.pop("addon_skus", None)
    used = {row["slug"] for row in result["collections"]}
    result["collections"] = list(result["collections"])
    for item in result["products"]:
        for name in ([] if 'category_ids' in item else [item["collection"], *item.get("additional_collections", "").splitlines()]):
            if name and name.casefold() not in known:
                known.add(name.casefold())
                result["collections"].append({"name": name, "slug": unique_slug({}, name, used, "collection"),
                                              "description": "", "seo_title": "", "seo_description": ""})
    # Compatibility metadata is derived solely from the saved checkboxes.
    result["checkout_addon_products"] = [
        item["slug"] for item in storefront_pages.checkout_addon_candidates(result)
    ]
    result["collections"] = [row for row in result["collections"] if visible(row)]
    if publish:
        issues = publication_issues(result)
        if issues:
            raise ValueError(issues[0])
    return result


def publication_issues(data):
    issues = []
    if any(data["shop"].get(k) for k in ("review_email", "review_sms", "review_qr")) and not any(
            p.get("review_store") and p.get("review_url") for p in data["locations"]):
        issues.append("Match at least one Google review link to a selling location.")
    visible_ids = {c.get("id") for c in data["collections"]}
    if data["shop"].get("review_sms") and not storefront_marketing.sms_ready():
        issues.append("Configure the Twilio review sender before enabling SMS.")
    if (data["shop"].get("review_email") or data["shop"].get("review_sms")) and not hosted_origin():
        issues.append("Verify the storefront origin before enabling review invitations.")
    for area in data["areas"]:
        if area.get("collection_id") and area["collection_id"] not in visible_ids:
            issues.append(f"Choose a visible collection for {area['name']}.")
    if not (data["shop"]["phone"] or data["shop"]["email"]) and any(
            row["availability"] == "call-only" for row in data["products"]):
        issues.append("Add a phone number or email for call-only products.")
    paths = storefront_pages.routes(data)
    for row in (data["shop"], *data["areas"], *data["pages"]):
        for entry in row.get("local_links", "").splitlines():
            target = entry.partition("|")[2].strip()
            if target not in paths or target in storefront_pages.PRIVATE_PAGES:
                issues.append(f"Choose a public website page for the local link {target}.")
    for redirect in data["redirects"]:
        old = redirect["old"]
        first = old.split("/", 2)[1].casefold()
        if (old.rstrip("/") + "/" in paths or old in {"", "/", "/robots.txt", "/sitemap.xml", "/storefront.json"}
                or first in (POS_PATHS | {"assets", "website-visitor"})
                or (first == "checkout" and (old.rstrip("/") != "/checkout/cart" or redirect["new"] != "/checkout/"))
                or redirect["new"] not in paths):
            issues.append(f"Check the old link {old} and destination {redirect['new']}. Use an unused path and an existing website page as its destination.")
    return issues


def check_saved(pos):
    with closing(pos.get_db()) as db:
        db.execute("BEGIN")
        revision, draft, published, _ = state(db, pos)
        data = snapshot(db, draft)
        issues = publication_issues(data)
        visible = {c["slug"] for c in data["collections"]}
        warnings = [f"{c['name']} is enabled but hidden by its parent." for c in draft["collections"]
                    if c.get("enabled", True) and c["slug"] not in visible]
        shop = draft["shop"]
        if (shop.get("order_history") or shop.get("inquiry_notices")) and not pos.statement_email.available(pos, pos.read_settings(db)):
            warnings.append("Configure SMTP and test delivery before using emailed codes or notices.")
        contact_origin = shop_origin(db)
        if not hosted_origin() and contact_origin and contact_origin != shop["website_url"]:
            warnings.append(f"Check the public website address. Shop settings list {contact_origin}.")
        live = apply_live_inventory(db, json.loads(published)) if published else None
        review = storefront_pages.search_review(data, live, draft)
        general = warnings.copy()
        warnings.extend(f"{row['path']} {hint}" for row in review for hint in row["messages"] + row["suggestions"])
        try:
            snapshot(db, draft, publish=True)
        except ValueError as exc:
            if str(exc) not in issues:
                issues.insert(0, str(exc))
        return {"pages":len(storefront_pages.routes(data)), "links":len(data["redirects"]),
                "revision":revision, "issues":issues, "warnings":warnings, "general":general, "review":review}


def shop_origin(db):
    """Only suggest the saved shop address when it is a valid HTTPS root."""
    row = db.execute("SELECT value FROM settings WHERE key='shop_website'").fetchone()
    try:
        return https_url({"website_url": row[0] if row else ""}, "website_url", website=True)
    except ValueError:
        return ""


def banner_clock(db, stores):
    return storefront_schedule.clock(db, stores[0]["id"] if stores else None)


def editor_design(db, draft):
    key = design_key(db)
    if key not in storefront_pages.DESIGNS:
        try:
            theme = storefront_themes.load(key)
        except ValueError:
            return {"design": "Garden (assigned theme unavailable)"}
        if theme.banners:
            clock = banner_clock(db, storefront_orders.locations(db))
            return {"design": theme.label, "banners": storefront_banners.editor(theme.banners, draft["shop"], clock)}
        return {"design": theme.label}
    return {"design": design_label(db)}


def model(db, pos):
    revision, draft, published, published_at = state(db, pos)
    hosting = hosting_available(db)
    enabled = activation_enabled(db)
    origin = hosted_origin()
    return {"revision": revision, "draft": draft, "published_at": published_at, "has_published": bool(published),
            "review_stores": storefront_orders.locations(db, include_hidden=True),
            "catalog": catalog_labels(db, draft), "hosting_available": hosting, "enabled": enabled,
            "live_enabled": hosting and enabled,
            "indexnow_configured": bool(origin and storefront_indexnow.verification_key(pos)),
            "published_origin": json.loads(published)["shop"]["website_url"] if published else "",
            "address_target": origin or shop_origin(db), "verified_origin": origin, **editor_design(db, draft)}


class OutdatedDraft(ValueError):
    pass


def page_fingerprints(data):
    """Track detail pages only. Site-wide lists depend on changing stock and ordering."""
    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    shop = data["shop"]
    common = {key: shop.get(key) for key in ("name", "website_url", "phone", "email", "order_url")}
    locality = storefront_pages.shop_locality(data)
    products = {row["slug"]: digest(row) for row in data["products"]}
    groups = {row.get("id"): (row["name"], row["slug"]) for row in data["collections"] if row.get("id")}
    for path, (section, row) in storefront_pages.routes(data).items():
        if section == "products":
            dependencies = [products.get(slug) for slug in row.get("addon_products", [])]
            categories = [groups.get(key) for key in row.get("category_ids", [])]
            parts = [common, products[row["slug"]], dependencies, categories]
            if locality and not (row.get("seo_title") and row.get("seo_description")):
                parts.append(locality)
            yield path, digest(parts)
        elif section in ("locations", "areas", "pages"):
            branches = [loc for loc in data["locations"] if section == "areas" and loc.get("delivery_slug") == row["slug"]]
            parts = [common, row]
            if branches:
                parts.append(branches)
            if section == "pages" and locality and not row.get("seo_title"):
                parts.append(locality)
            yield path, digest(parts)
        elif section == "policy":
            yield path, digest([common, shop[row], shop.get(row + "_html")])


def page_history(db):
    return {path: (fingerprint, modified) for path, fingerprint, modified in
            db.execute("SELECT path,fingerprint,modified FROM storefront_page_history")}


def record_page_changes(db, live, previous, timestamp):
    # A pre-upgrade or restored snapshot has no reliable per-page dates.
    history = page_history(db)
    before = dict(page_fingerprints(json.loads(previous))) if previous else {}
    db.execute("DELETE FROM storefront_page_history")
    changes = []
    for path, fingerprint in page_fingerprints(live):
        saved, modified = history.get(path, (None, None))
        if before.get(path) != fingerprint:
            modified = timestamp
        elif saved != fingerprint:
            modified = None
        changes.append((path, fingerprint, modified))
    db.executemany("INSERT INTO storefront_page_history VALUES (?,?,?)", changes)


def save(pos, body, *, operation="save draft", background=None):
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        revision, draft, published, published_at = state(db, pos)
        previous = published if background is not None and live_enabled(db) else None
        if type(body.get("revision")) is not int or body["revision"] != revision:
            raise OutdatedDraft("Someone changed this website. Reload Website settings before saving again.")
        if operation == "publish":
            if draft["shop"].get("order_history") and not pos.statement_email.available(pos, pos.read_settings(db)):
                raise ValueError("Configure the SMTP relay before enabling customer order history.")
            db.execute("DELETE FROM storefront_codes")
            backfill_image_sizes(db)
            live = snapshot(db, draft, publish=True)
            published_at = pos.now_iso()
            record_page_changes(db, live, published, published_at)
            published = serialized(live)
        elif operation == "address":
            target = hosted_origin() or shop_origin(db)
            if not published or not target or body.get("target") != target:
                raise ValueError("Check the shop website address and reload Website settings.")
            # A full publish would also publish unrelated edits and refresh the catalog.
            draft = json.loads(db.execute("SELECT draft FROM storefront WHERE id=1").fetchone()[0])
            live = json.loads(published)
            live["shop"]["website_url"] = target
            draft["shop"]["website_url"] = target
            published = serialized(live)
        elif operation == "unpublish":
            db.execute("DELETE FROM storefront_page_history")
            published = published_at = None
            set_activation(db, False)
        elif operation == "activation":
            enabled = body.get("enabled")
            if type(enabled) is not bool:
                raise ValueError("Choose whether to enable the hosted storefront.")
            if enabled and not hosting_available(db):
                raise ValueError("Hosted storefronts are not available on this installation.")
            if enabled and not published:
                raise ValueError("Publish a saved draft before enabling the storefront.")
            set_activation(db, enabled)
            operation = "enable" if enabled else "disable"
        else:
            if not isinstance(body.get("draft"), dict):
                raise ValueError("Send the website draft.")
            draft = normalize(db, body["draft"], previous=draft)
        db.execute("""INSERT INTO storefront VALUES (1,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,draft=excluded.draft,
            published=excluded.published,published_at=excluded.published_at""",
                   (revision + 1, serialized(draft), published, published_at))
        pos.audit(db, "storefront", 1, operation, revision, revision + 1)
        result = model(db, pos)
        notify = (background is not None and operation in ("publish", "enable") and published
                  and previous != published and live_enabled(db) and storefront_indexnow.verification_key(pos))
    if notify:
        background.add_task(storefront_indexnow.notify, pos, previous, published)
    return result


def remember_image_size(db, name, payload):
    try:
        with Image.open(BytesIO(payload)) as image:
            width, height = image.size
    except (OSError, ValueError, Image.DecompressionBombError):
        width = height = 0
    db.execute("INSERT OR REPLACE INTO storefront_image_sizes VALUES (?,?,?)", (name, width, height))


def backfill_image_sizes(db):
    """Read legacy images in bounded batches at migration or publication, never on a GET."""
    db.execute("DELETE FROM storefront_image_sizes WHERE name NOT IN (SELECT name FROM storefront_photos)")
    while True:
        names = db.execute("""SELECT name FROM storefront_photos WHERE name NOT IN
            (SELECT name FROM storefront_image_sizes) LIMIT 64""").fetchall()
        if not names:
            return
        for (name,) in names:
            payload = db.execute("SELECT data FROM storefront_photos WHERE name=?", (name,)).fetchone()[0]
            remember_image_size(db, name, payload)


def upload(pos, payload):
    mime, data = proposal_images.clean_image(base64.b64encode(payload).decode("ascii"))
    name = f"{hashlib.sha256(data).hexdigest()[:32]}.{EXTENSIONS[mime]}"
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        remember_image_size(db, name, data)
        if db.execute("SELECT 1 FROM storefront_photos WHERE name=?", (name,)).fetchone():
            return {"photo": name}
        _, draft, published, _ = state(db, pos)
        in_use = photo_names(draft) | (photo_names(json.loads(published)) if published else set())
        db.executemany("DELETE FROM storefront_photos WHERE name=? AND created_at<datetime('now','-1 day')",
                       [(row[0],) for row in db.execute("SELECT name FROM storefront_photos") if row[0] not in in_use])
        stored = db.execute("SELECT coalesce(sum(length(data)),0) FROM storefront_photos").fetchone()[0]
        if stored + len(data) > MAX_PHOTOS:
            raise ValueError("Website photo storage is full. Remove unused photos or choose smaller images.")
        db.execute("INSERT INTO storefront_photos VALUES (?,?,?,datetime('now'))", (name, mime, data))
    return {"photo": name}


def operator_setting(db, key, fallback):
    row = db.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
    return row[0] if row is not None else fallback


def hosting_available(db=None):
    fallback = os.environ.get("POS_STOREFRONT_PUBLIC", "0")
    return (operator_setting(db, "operator_storefront_hosting", fallback) if db is not None else fallback) == "1"


def activation_enabled(db):
    return db.execute("SELECT 1 FROM meta WHERE k=? AND v='1'", (ACTIVATION_KEY,)).fetchone() is not None


def set_activation(db, enabled):
    if enabled:
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES (?,'1')", (ACTIVATION_KEY,))
    else:
        db.execute("DELETE FROM meta WHERE k=?", (ACTIVATION_KEY,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='storefront_codes'").fetchone():
            db.execute("DELETE FROM storefront_codes")


def live_enabled(db):
    return hosting_available(db) and activation_enabled(db)


def design_key(db=None):
    fallback = os.environ.get("POS_STOREFRONT_DESIGN", "garden")
    return operator_setting(db, "operator_storefront_design", fallback) if db is not None else fallback


def design_label(db=None):
    try:
        return storefront_pages.design_label(design_key(db))
    except ValueError:
        return "Garden (assigned theme unavailable)"


def pos_home(request):
    return "/pos" if request.state.storefront_live else "/"


def public_request(request):
    path = request.url.path
    return (request.state.storefront_live and path.lstrip("/").split("/", 1)[0].casefold() not in POS_PATHS
            and not (path == "/" and POS_QUERY.intersection(request.query_params)))


@lru_cache(maxsize=12)
def card_thumbnail(data, width):
    # Originals are already sanitized and size limited at upload.
    with Image.open(BytesIO(data)) as original:
        original.thumbnail((width, width * 2), Image.Resampling.LANCZOS)
        output = BytesIO()
        original.save(output, format="WEBP", quality=82)
        return output.getvalue()


def photo_response(db, name, width=""):
    if not PHOTO.fullmatch(name):
        return Response(status_code=404)
    found = db.execute("SELECT mime,data FROM storefront_photos WHERE name=?", (name,)).fetchone()
    if not found or found["mime"] not in EXTENSIONS:
        return Response(status_code=404)
    if width in storefront_pages.CARD_WIDTHS:
        return Response(card_thumbnail(found["data"], int(width)), media_type="image/webp")
    return Response(found["data"], media_type=found["mime"])


def apply_live_inventory(db, data):
    """Reflect current catalog stock and active holds without changing published content."""
    stock = {row[0].casefold(): (row[1], row[2], row[3]) for row in db.execute(
        "SELECT sku,stock_status,stock_quantity,disabled FROM catalog WHERE sku IS NOT NULL")}
    held = {row[0].casefold(): row[1] for row in db.execute("""
        SELECT l.sku, sum(l.quantity) FROM inventory_reservation_lines l
        JOIN inventory_reservations r ON r.request_key=l.request_key
        WHERE r.state='reserved' GROUP BY l.sku""")}
    for product in data.get("products", []):
        sku = product.get("sku")
        if not sku:
            continue
        key = sku.casefold()
        current = stock.get(key)
        if not current or current[2] or current[0] == "out-of-stock" or (
            current[1] not in (None, -1) and current[1] - held.get(key, 0) <= 0
        ):
            product["availability"] = "sold-out"
        elif "catalog_previous_availability" in product:
            product["availability"] = product["catalog_previous_availability"]
    return data


def filter_unavailable(data):
    """Filter a request-local snapshot only. A release or restock can restore all links."""
    if not data["shop"].get("hide_sold_out"):
        return set()
    hidden = {p["slug"] for p in data["products"] if p["availability"] == "sold-out"}
    if not hidden:
        return set()
    data["products"] = [p for p in data["products"] if p["slug"] not in hidden]
    for item in data["products"]:
        item["addon_products"] = [s for s in item.get("addon_products", []) if s not in hidden]
    data["checkout_addon_products"] = [s for s in data.get("checkout_addon_products", []) if s not in hidden]
    paths = {"/products/" + slug + "/" for slug in hidden}
    return paths | {r["old"] for r in data["redirects"] if r["new"] in paths}


def demo_themes():
    return storefront_themes.DEMO_THEMES


def file_response(pos, route, *, draft=False, query="", host="", width="", demo_theme=None):
    if draft and getattr(pos, "LIVE_DEMO", False):
        return Response(status_code=404)
    with closing(pos.get_db()) as db, db:
        db.execute("BEGIN")
        if draft:
            _, edited, _, _ = state(db, pos)
            data = snapshot(db, edited)
        else:
            row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
            if not row or not row["published"] or not live_enabled(db):
                return Response(status_code=404)
            data = initialize_checkout_addons(json.loads(row["published"]))
            origin = hosted_origin()
            if origin:
                key = storefront_indexnow.verification_key(pos)
                if (key and route == f"/{key}.txt" and host == urlsplit(origin).hostname
                        and data["shop"]["website_url"] == origin):
                    return Response(key, media_type="text/plain", headers={
                        "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})
                data["shop"]["website_url"] = origin
                aliases = {name.strip().lower() for name in os.getenv("POS_STOREFRONT_ALIASES", "").split(",") if name.strip()}
                if host in aliases and host != urlsplit(origin).hostname:
                    target = public_destination(route, data)
                    if target and target not in storefront_pages.PRIVATE_PAGES:
                        return RedirectResponse(origin + target + ("?" + query if query else ""), status_code=308)
        if route in (storefront_pages.FAVICON, storefront_pages.TOUCH_ICON):
            # The public website can be reachable while the POS /static paths are LAN-only.
            icon = pos.APP / "static" / route.removeprefix("/assets/")
            response = Response(icon.read_bytes(), media_type="image/png")
        elif route.startswith("/assets/") and PHOTO.fullmatch(route.rsplit("/", 1)[-1]):
            name = route.removeprefix("/assets/")
            if name not in photo_names(data):
                return Response(status_code=404)
            response = photo_response(db, name, width)
        elif route == "/assets/cart.js" and not draft:
            response = Response(storefront_orders.ASSET.read_text(encoding="utf-8"), media_type="text/javascript")
        elif route in ("/assets/cardpointe-tokenizer.js","/assets/storefront-payment.js") and not draft:
            asset=storefront_orders.ASSET.parent / route.rsplit("/",1)[1]
            response=Response(asset.read_text(encoding="utf-8"),media_type="text/javascript")
        elif draft and route in {"/storefront.json", "/robots.txt", "/sitemap.xml", "/checkout/"}:
            return Response(status_code=404)
        else:
            if not draft:
                data = apply_live_inventory(db, data)
                data["checkout_addon_products"] = [
                    item["slug"] for item in storefront_pages.checkout_addon_candidates(data)
                ]
            unavailable = filter_unavailable(data)
            if route in unavailable or route.rstrip("/") + "/" in unavailable:
                # Never permanently redirect a temporarily held item.
                directory = route if route.endswith("/") else route.rsplit("/", 1)[0] + "/"
                target = storefront_pages.relative(directory, "/catalog/")
                return RedirectResponse(target + ("?" + query if query else ""), status_code=307,
                                        headers={"Cache-Control": "private, no-store"})
            if route == "/sitemap.xml":
                history = page_history(db)
                # Live holds, stock updates and changed domains can invalidate a publish date.
                data["_modified"] = {path: history[path][1] for path, digest in page_fingerprints(data)
                                     if path in history and history[path][0] == digest}
            stores = []
            if route not in ("/sitemap.xml","/robots.txt","/storefront.json") and not route.startswith("/assets/"):
                stores = storefront_orders.locations(db)
                storefront_schedule.decorate(db, data, stores)
            design, demo_bar = design_key(db), ""
            if getattr(pos, "LIVE_DEMO", False) and not draft:
                design, demo_bar = pos.demo.theme_bar(demo_themes(), demo_theme, design, query, pos.demo.generation(db))
            rendered = storefront_pages.render(data, route, preview=draft, design=design, query=query, demo_bar=demo_bar,
                                                shop_day=lambda: banner_clock(db, stores).date())
            if rendered:
                content, mime = rendered
                if mime == "text/html":
                    content = storefront_pages.size_photos(content, db, data)
                response = Response(content, media_type=mime)
                if mime == "text/html" and '<meta name="robots" content="noindex, nofollow">' in content:
                    response.headers["X-Robots-Tag"] = "noindex, nofollow"
            elif not draft:
                destination = public_destination(route, data)
                if not destination or destination == route:
                    return Response(status_code=404)
                directory = route if route.endswith("/") else route.rsplit("/", 1)[0] + "/"
                target = destination if route.startswith("//") else storefront_pages.relative(directory, destination)
                response = RedirectResponse(target + ("?" + query if query else ""), status_code=308)
                if destination in storefront_pages.PRIVATE_PAGES:
                    response.headers["X-Robots-Tag"] = "noindex, nofollow"
            else:
                return Response(status_code=404)
        cache = "private, no-store"
        if not draft and response.status_code == 200:
            # Only the published, allowlisted photo branch and known non-payment assets.
            # Keep a short removal window, including when theme or catalog assignments change.
            if route.startswith("/assets/") and PHOTO.fullmatch(route[8:]) and width in ("", *storefront_pages.CARD_WIDTHS):
                cache = "public, max-age=300, must-revalidate"
            elif route in {"/assets/site.css", "/assets/theme.css", "/assets/cart.js", storefront_pages.FAVICON,
                           storefront_pages.TOUCH_ICON} or route.startswith("/assets/theme/"):
                cache = "public, max-age=60, must-revalidate"
        if getattr(pos, "LIVE_DEMO", False) and not draft:
            # Keep content-addressed product images cacheable across theme changes.
            if not (route.startswith("/assets/") and PHOTO.fullmatch(route[8:])):
                cache = "private, no-store"
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
            if route == "/robots.txt":
                return Response("User-agent: *\nDisallow: /\n", media_type="text/plain")
            if response.headers.get("content-type", "").startswith("text/html"):
                response.set_cookie("demo_theme", design, secure=True, httponly=True, samesite="lax")
        response.headers["Cache-Control"] = cache
        response.headers["Content-Security-Policy"] = ("default-src 'none'; img-src 'self'; style-src 'self'; "
                                                       "script-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
        if route.startswith(("/locations/", "/delivery/")) and b' data-store-map>' in response.body:
            response.headers["Content-Security-Policy"] += "; frame-src https://www.google.com/maps"
        if not draft and route=="/checkout/" and not getattr(pos, "LIVE_DEMO", False):
            if __package__:
                from . import storefront_payments
            else:
                import storefront_payments
            try:
                site=storefront_payments.payment_site(pos) if storefront_payments.enabled(pos) else ""
                if re.fullmatch(r"[A-Za-z0-9-]{1,63}",site):
                    response.headers["Content-Security-Policy"]+="; frame-src https://"+site+".cardconnect.com"
            except (ValueError,OSError,KeyError):
                pass
        if draft or route in storefront_pages.PRIVATE_PAGES:
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response


def install(pos):
    if __package__:
        from . import storefront_payments
    else:
        import storefront_payments
    app = pos.app
    base = "/api/admin/storefront"
    storefront_orders.install(pos, sys.modules[__name__])
    storefront_visitors.install(pos, sys.modules[__name__])
    storefront_marketing.install(pos, sys.modules[__name__])
    storefront_payments.install(pos, sys.modules[__name__])

    def denied():
        actor = staff.CURRENT.get()
        return (pos.DEMO_MODE and not getattr(pos, "LIVE_DEMO", False)) or not actor or not actor.admin or actor.must_change_password

    def forbidden():
        return JSONResponse({"error": "Sign in as an administrator to manage the website."}, 403)

    async def action(function, *args, **kwargs):
        if denied():
            return forbidden()
        try:
            return await run_in_threadpool(function, *args, **kwargs)
        except OutdatedDraft as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        except sqlite3.Error:
            pos.LOGGER.exception("Storefront failed")
            return JSONResponse({"error": "The website could not be updated. Try again."}, 500)

    def read_model():
        with closing(pos.get_db()) as db, db:
            db.execute("BEGIN")
            return model(db, pos)

    @app.get(base)
    async def storefront_editor():
        return await action(read_model)

    @app.get(base + "/schedule")
    async def read_schedule():
        return await action(storefront_schedule.manage, pos)

    @app.put(base + "/schedule")
    async def update_schedule(request: Request):
        if denied():
            return forbidden()
        return await action(storefront_schedule.manage, pos, await json_object(request, 512 * 1024))

    @app.get(base + "/marketing")
    async def marketing_report():
        return await action(storefront_marketing.report, pos)

    @app.get(base + "/check")
    async def check_storefront():
        return await action(check_saved, pos)

    @app.put(base)
    async def save_storefront(request: Request):
        if denied():
            return forbidden()
        return await action(save, pos, await json_object(request, MAX_DOCUMENT))

    @app.post(base + "/address")
    async def update_storefront_address(request: Request):
        if denied():
            return forbidden()
        return await action(save, pos, await json_object(request), operation="address")

    @app.post(base + "/publish")
    async def publish_storefront(request: Request, background: BackgroundTasks):
        if denied():
            return forbidden()
        return await action(save, pos, await json_object(request), operation="publish", background=background)

    @app.post(base + "/unpublish")
    async def unpublish_storefront(request: Request):
        if denied():
            return forbidden()
        return await action(save, pos, await json_object(request), operation="unpublish")

    @app.post(base + "/activation")
    async def activate_storefront(request: Request, background: BackgroundTasks):
        if denied():
            return forbidden()
        return await action(save, pos, await json_object(request), operation="activation", background=background)

    @app.post(base + "/photos")
    async def upload_storefront_photo(request: Request):
        if denied():
            return forbidden()
        return await action(upload, pos, await bounded_body(request, proposal_images.MAX_IMAGE_BYTES))

    @app.get(base + "/photos/{name}")
    async def storefront_photo(name: str):
        def read_photo():
            with closing(pos.get_db()) as db:
                return photo_response(db, name)
        return await action(read_photo)

    @app.get(base + "/preview/{path:path}")
    async def preview_storefront(path: str, request: Request, width: str = ""):
        return await action(file_response, pos, "/" + path, draft=True, query=request.url.query, width=width)

def install_public(pos):
    app = pos.app

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def public_storefront(path: str, request: Request):
        if not public_request(request):
            return Response(status_code=404)
        return await public_page(pos, "/" + path, request)


async def public_page(pos, path, request):
    try:
        response = await run_in_threadpool(file_response, pos, path, host=request.url.hostname,
                                           query=request.url.query, width=request.query_params.get("width", ""),
                                           demo_theme=request.query_params.get("theme", request.cookies.get("demo_theme")))
        request.state.storefront_indexable = (
            response.status_code in (200, 308) and "X-Robots-Tag" not in response.headers
        )
        return response
    except ValueError:
        return Response("The website is temporarily unavailable.", 503, media_type="text/plain")





