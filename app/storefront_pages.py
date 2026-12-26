"""Render the same crawlable website for preview, hosting, and static export."""
from datetime import date
from functools import cache
from html import escape
import json
from hashlib import sha256
import os
from pathlib import Path
from posixpath import relpath
import re
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from jinja2 import Environment

if __package__:
    from . import storefront_banners, storefront_themes, storefront_rich, order_occasions
else:
    import storefront_banners, storefront_themes, storefront_rich, order_occasions

STYLE = Path(__file__).resolve().parent / "static" / "storefront.css"
FAVICON = "/assets/flower-shop-pos-64.png"
TOUCH_ICON = "/assets/flower-shop-pos-192.png"
DESIGNS = {
    "garden": {"label": "Garden", "style": ""},
    "atelier": {"label": "Atelier", "style": """
:root{--paper:#fffaf4;--ink:#3c262f;--accent:#6b4054;--rule:#e8d7d7;--card:#fff}
.hero{background:#f2e4e3}
.brand{font-style:italic}
.top-inner{flex-direction:column}
.product-card img{aspect-ratio:3/4}
"""},
}
ASSET = re.compile(r"[a-f0-9]{32}\.(?:jpg|png|webp)")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CARD_WIDTHS = ("320", "640")
PRIVATE_PAGES = {"/checkout/", "/customer/account/", "/storefront.json"}
PREFIXES = {"products": "products", "collections": "collections", "locations": "locations",
            "areas": "delivery", "pages": "pages"}
POLICIES = {"delivery": "Delivery", "substitutions": "Substitutions", "returns": "Returns", "privacy": "Privacy"}


def esc(value):
    return escape(str(value or ""), quote=True)


def url_for(section, item):
    return f"/{PREFIXES[section]}/{item['slug']}/"


def routes(data):
    result = {"/": ("home", None), "/catalog/": ("catalog", None),
              "/contact/": ("contact", None), "/delivery/": ("delivery", None), "/checkout/": ("checkout", None)}
    shop = data["shop"]
    result["/sitemap/"] = ("sitemap", None)
    if shop.get("consultations"):
        result["/request-a-consultation/"] = ("consultation", None)
    if shop.get("order_history"):
        result["/customer/account/"] = ("history", None)
    if shop["about"]:
        result["/about/"] = ("about", None)
    result.update({f"/policies/{key}/": ("policy", key) for key in POLICIES if shop[key]})
    for section in PREFIXES:
        for item in data[section]:
            if not SLUG.fullmatch(item["slug"]):
                raise ValueError("A saved website page has an invalid link.")
            result[url_for(section, item)] = section, item
    return result


def relative(path, target):
    # Paths end in slashes for pages, so both the ZIP and nested preview work.
    current = path.lstrip("/") or "."
    href = relpath(target.lstrip("/") or ".", current)
    return href + ("/" if target.endswith("/") else "")


def outside(url):
    try:
        parsed = urlsplit(url)
        if storefront_rich.pos_link(parsed.path):
            return ""
        return url if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password else ""
    except (ValueError, TypeError):
        return ""


def link(path, target, label, *, css=""):
    return f'<a class="{esc(css)}" href="{esc(relative(path, target))}">{esc(label)}</a>'


def external(url, label, *, css=""):
    return f'<a class="{esc(css)}" href="{esc(url)}">{esc(label)}</a>' if (url := outside(url)) else ""


def phone(value, *, css=""):
    number = re.sub(r"[^+0-9]", "", value)
    return f'<a class="{esc(css)}" href="tel:{esc(number)}">{esc(value)}</a>' if number else ""


def email(value):
    return f'<a href="mailto:{quote(value, safe="@.+-")}">{esc(value)}</a>' if value else ""


def paragraphs(text):
    return "".join(f"<p>{esc(line).replace(chr(10), '<br>')}</p>" for line in re.split(r"\n\s*\n", text) if line.strip())


def page_heading(title, row, key):
    formatted = row.get(key + "_html")
    if not formatted:
        return heading(title, row[key])
    html, _ = storefront_rich.clean(formatted)
    return heading(title) + '<div class="shop-prose">' + html + '</div>'


def page_intro(copy, media, *, bloom, actions=""):
    """Group the introduction beside a photo or map only in the Bloom layout."""
    if not bloom:
        return copy + media + actions
    buttons = f'<div class="page-actions">{actions}</div>' if actions else ""
    return f'<div class="page-intro">{copy}{buttons}</div>{media}'


PHOTO_TAG = re.compile(
    r"""<img\b[^<>]*?\bsrc=["'](?:\.\.?/|/)*assets/([a-f0-9]{32}\.(?:jpg|png|webp))(?:\?width=(?:320|640))?["'][^<>]*>""", re.I)


def size_photos(html, db, data):
    """Cover theme templates as well as core images, without exposing unpublished filenames."""
    names = set(PHOTO_TAG.findall(html))
    if not names:
        return html
    sizes = {name: (w, h) for name, w, h in db.execute(
        "SELECT name,width,height FROM storefront_image_sizes WHERE width>0 AND height>0") if name in names}

    def resize(match):
        tag, name = match[0], match[1]
        extra = ""
        if name in sizes and not re.search(r"\s(?:width|height)=", tag, re.I):
            w, h = sizes[name]
            extra += f' width="{w}" height="{h}"'
        if not re.search(r"\s(?:loading|fetchpriority)=", tag, re.I) and name != data["shop"].get("logo"):
            extra += ' loading="lazy"'
        return tag[:-1].rstrip("/") + extra + ">"
    return PHOTO_TAG.sub(resize, html)


def image(path, item, *, lazy=True, card=False):
    name = item.get("photo", "")
    if not ASSET.fullmatch(name):
        return ""
    loading = ' loading="lazy"' if lazy else ' loading="eager"'
    if not lazy and (path == "/" or path.startswith("/products/")):
        loading += ' fetchpriority="high"'
    url = esc(relative(path, "/assets/" + name))
    responsive = ""
    if card:
        candidates = ", ".join(f"{url}?width={width} {width}w" for width in CARD_WIDTHS)
        responsive = (f' width="320" height="320" srcset="{candidates}" '
                      'sizes="(max-width: 600px) 95vw, (max-width: 900px) 48vw, 320px"')
    return f'<img src="{url}"{responsive} alt="{esc(item.get("photo_alt") or item.get("title") or item.get("caption") or item.get("name"))}"{loading} decoding="async">'


def gallery(path, page):
    pictures = []
    for row in page.get("gallery", []):
        if not ASSET.fullmatch(row.get("photo", "")):
            continue
        url = esc(relative(path, "/assets/" + row["photo"]))
        caption = f'<figcaption>{esc(row["caption"])}</figcaption>' if row.get("caption") else ""
        label = esc(row.get("photo_alt") or row.get("caption") or f"View photo {len(pictures) + 1}")
        pictures.append(f'<figure><a href="{url}" aria-label="{label}">{image(path, row)}</a>{caption}</figure>')
    return '<div class="page-gallery">' + "".join(pictures) + '</div>' if pictures else ""


def price(cents):
    return "Call for price" if cents is None else f"${cents / 100:,.2f}"


def map_address(row):
    return ", ".join(filter(None, (row.get("address"), row.get("city"), row.get("region"), row.get("zip"))))


def directions_url(row):
    destination = quote(row.get("map_query") or map_address(row), safe="")
    return outside(row.get("directions_url", "")) or "https://www.google.com/maps/dir/?api=1&destination=" + destination


def store_map(row, anchor="store-map"):
    if row.get("map_mode") == "off" or not (row.get("map_query") or (row.get("address") and row.get("city"))):
        return ""
    address = map_address(row)
    query = quote(row.get("map_query") or address, safe="")
    zoom = row.get("map_zoom") or "16"
    directions = directions_url(row)
    name = esc(row["name"])
    return (f'<section id="{anchor}" data-store-map><h2>Find {name}</h2><p>{esc(address)}</p>'
            f'<iframe loading="lazy" title="Map showing {name}" referrerpolicy="no-referrer" '
            f'src="https://www.google.com/maps?q={query}&amp;z={esc(zoom)}&amp;output=embed"></iframe>'
            f'<a class="button" href="{esc(directions)}">'
            f'Get directions to {esc(row["city"])}</a></section>')


DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def weekly_hours(text):
    """Only encode explicit, unambiguous storefront hours. Never infer from free text."""
    rows = []
    seen = set()
    for line in text.splitlines():
        match = re.fullmatch(r"(Mo|Tu|We|Th|Fr|Sa|Su) ([01]\d:[0-5]\d|2[0-3]:[0-5]\d)-([01]\d:[0-5]\d|2[0-3]:[0-5]\d)", line.strip())
        if not match or match[1] in seen or match[2] >= match[3]:
            raise ValueError("Enter one opening interval per day, such as Mo 09:00-17:00.")
        seen.add(match[1])
        rows.append({"@type": "OpeningHoursSpecification",
                     "dayOfWeek": next(day for day in DAYS if day.startswith(match[1])),
                     "opens": match[2], "closes": match[3]})
    return rows


def related_links(data, path, item):
    if not item.get("local_links"):
        return ""
    allowed = routes(data).keys() - PRIVATE_PAGES - {path}
    links = []
    for line in item["local_links"].splitlines():
        label, _, url = line.partition("|")
        if url.strip() in allowed and label.strip():
            links.append(link(path, url.strip(), label.strip()))
    return '<nav class="local-links" aria-label="Local services">' + "".join(links) + '</nav>' if links else ""


def local_home(data, path):
    shop = data["shop"]
    if not shop.get("local_intro"):
        return ""
    towns = {a["slug"]: a for a in data["areas"]}
    cards = []
    for place in data["locations"]:
        town = towns.get(place.get("delivery_slug"))
        if not town:
            continue
        cards.append('<article>' + image(path, place) + '<div><h3>' + esc(place["city"] or place["name"]) +
                     '</h3><p>' + esc(place["address"]) + '</p>' +
                     link(path, url_for("areas", town), "Order for delivery") +
                     link(path, url_for("locations", place), "Hours and directions") + '</div></article>')
    return ('<section class="local-home"><h2>' + esc(shop["local_intro"]) + '</h2>' +
            '<div class="local-places">' + "".join(cards) + '</div>' + related_links(data, path, shop) + '</section>')


def town_details(data, path, item):
    parts = []
    for place in data["locations"]:
        if place.get("delivery_slug") == item["slug"]:
            parts.append('<div class="local-branch">' + image(path, place) + '<div><h2>' + esc(place["name"]) +
                         '</h2>' + paragraphs(place["description"]) + phone(place["phone"] or data["shop"]["phone"]) +
                         link(path, url_for("locations", place), "Visit the shop") + '</div></div>')
    for line in item.get("questions", "").splitlines():
        question, _, answer = line.partition("|")
        parts.append('<details class="local-question"><summary>' + esc(question.strip()) +
                     '</summary>' + paragraphs(answer.strip()) + '</details>')
    return "".join(parts) + related_links(data, path, item)


def town_maps(data, area):
    if area.get("kind", "town") != "town":
        return ""
    return "".join(store_map(row, "store-map-" + str(i)) for i, row in enumerate(data["locations"])
                   if not row.get("map_mode") and row["city"].strip().casefold() == area["name"].strip().casefold()
                   and (not area.get("region") or row["region"].casefold() == area["region"].casefold()))


def addresses(data, path):
    output = []
    for row in data["locations"]:
        target = url_for("locations", row)
        output.append(f'<article><h3>{link(path, target, row["name"])}</h3>'
                      f'{location_details(row)}</article>')
    return '<div class="grid locations">' + "".join(output) + "</div>" if output else ""


def location_details(row):
    locality = ", ".join(value for value in (row["city"], " ".join(filter(None, (row["region"], row["zip"])))) if value)
    directions = external(row["directions_url"], "Get directions")
    return (f'<address>{esc(row["address"])}<br>{esc(locality)}<br>{phone(row["phone"])}</address>'
            f'{paragraphs(row["hours"])}{paragraphs(row["special_hours"])}{directions}')


def chips(path, section, rows):
    return '<ul class="links">' + "".join(
        f'<li>{link(path, url_for(section, row), row.get("name") or row["title"])}</li>' for row in rows) + "</ul>"


def category_key(row):
    return row.get('id') or 'legacy:' + row['name'].casefold()


def category_parent(row):
    return row.get('parent_id') or ('legacy:' + row['parent'].casefold() if row.get('parent') else '')


def belongs_to_category(product, category):
    if 'category_ids' in product:
        return category.get('id') in product['category_ids']
    return category['name'].casefold() in {name.casefold() for name in
        [product.get('collection', ''), *product.get('additional_collections', '').splitlines()]}


def collection_covers(collections, products, hero=""):
    """Prefer assigned photos, then distinct direct matches, then descendants."""
    parents = {row["category_key"]: row["parent_key"] for row in collections}
    choices = {key: [] for key in parents}
    for product in products:
        if product["photo_url"]:
            for key in product["category_keys"]:
                choices[key].append(product["photo_url"])
    used = {hero, *(row.get("photo_url", "") for row in collections)}
    covers = {}
    for row in collections:
        key = row["category_key"]
        photos = choices[key]
        photo = row.get("photo_url") or next((p for p in photos if p not in used), None)
        if photo or photos:
            covers[key] = photo or photos[0]
            used.add(covers[key])
    # Seed direct matches first. Each parent is visited at most once, even in a cycle.
    for key, photo in list(covers.items()):
        parent = parents.get(key)
        while parent and parent not in covers:
            covers[parent] = photo
            parent = parents.get(parent)
    for row in collections:
        row["cover_photo_url"] = covers.get(row["category_key"], "")


def collection_tree(path, rows, parent=""):
    children = [row for row in rows if category_parent(row) == parent]
    if not children:
        return ""
    return '<ul class="links">' + "".join(
        f'<li>{link(path, url_for("collections", row), row["name"])}'
        + collection_tree(path, rows, category_key(row)) + '</li>' for row in children) + '</ul>'


def products(path, rows):
    if not rows:
        return "<p>Contact the shop for current arrangements.</p>"
    return '<div class="grid product-grid">' + "".join(product_card(path, row) for row in rows) + "</div>"


def visitor_form(path, action, preview):
    history = action == "code"
    endpoint = relative(path, "/website-visitor/" + action)
    fields = '<label>Email address<input name="email" type="email" autocomplete="email" maxlength="254" required></label>'
    if history:
        fields += ('<label hidden data-code>One-time code<input name="code" inputmode="numeric" '
                   'autocomplete="one-time-code" pattern="[0-9]{8}" maxlength="8"></label>')
        label = "Email me a code"
    else:
        fields = '<label>Your name<input name="name" autocomplete="name" maxlength="120" required></label>' + fields
        fields += '<label>Phone (optional)<input name="phone" type="tel" autocomplete="tel" maxlength="40"></label>'
        if action == "consultation":
            fields += ('<label>Event location<input name="location" maxlength="240"></label>'
                       '<label>Event date<input name="date" type="date"></label>'
                       '<label>Estimated guests<input name="guests" type="number" min="0" max="999999"></label>')
        fields += '<label>Message<textarea name="message" rows="5" maxlength="4000" required></textarea></label>'
        label = "Send inquiry"
    disabled = ' disabled' if preview else ''
    note = '<p>Sending is disabled in this preview.</p>' if preview else '<noscript>Enable JavaScript to use this form.</noscript>'
    return (f'<section class="visitor">{note}<form method="post" action="{esc(endpoint)}" data-visitor="{action}">'
            f'<fieldset{disabled}>{fields}<label hidden>Leave empty<input name="website" tabindex="-1" autocomplete="off"></label>'
            f'<button type="submit" class="button"{disabled}>{label}</button></fieldset></form>'
            '<p role="status"></p><div data-history></div></section>')


PAGE_SIZE = 48


def listing_page(data, section, item, query):
    """Match across the entire publication in saved order, then take a page."""
    try:
        params = dict(parse_qsl(query, max_num_fields=64))
    except ValueError:
        return None
    number = params.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", number):
        return None
    page = int(number)
    filters = {key: params[key].strip()[:200] for key in ("q", "group", "min", "max", "available")
               if params.get(key, "").strip()}
    terms = filters.get("q", "").casefold().split()
    def money(key, default):
        if key not in filters:
            return default
        raw = filters[key]
        if not re.fullmatch(r"[0-9]{1,8}(?:[.][0-9]{1,2})?", raw):
            raise ValueError
        whole, _, fraction = raw.partition(".")
        return 100 * int(whole) + int(fraction.ljust(2, "0"))
    try:
        low, high = money("min", 0), money("max", 100_000_000)
    except ValueError:
        return None
    membership = category_memberships(data["collections"])
    groups = {category_key(item)} if section == "collections" else set()
    if "group" in filters:
        groups.add(filters["group"])
    matches = []
    for row in data["products"]:
        if groups and not groups.issubset(membership(row)):
            continue
        if "available" in filters and row["availability"] == "sold-out":
            continue
        if terms:
            words = search_words(row).casefold()
            if not all(term in words for term in terms):
                continue
        if ("min" in filters or "max" in filters) and not any(
                low <= cents <= high for _, _, cents in price_choices(row)):
            continue
        matches.append(row)
    start = (page - 1) * PAGE_SIZE
    if start and start >= len(matches):
        return None
    return {**data, "products": matches[start:start+PAGE_SIZE], "listing": {
        "number": page, "filters": filters, "total": len(matches),
        "pages": max(1, (len(matches)+PAGE_SIZE-1)//PAGE_SIZE), "invalid_range": low > high}}


def pager(data):
    listing = data.get("listing")
    if not listing or listing["pages"] < 2:
        return ""
    page, last = listing["number"], listing["pages"]
    def anchor(n, label):
        params = dict(listing["filters"])
        if n > 1:
            params["page"] = n
        href = "?" + urlencode(params) if params else "./"
        return f'<a href="{esc(href)}">{label}</a>'
    links = [anchor(page-1, "Previous")] if page > 1 else []
    for n in range(1, last+1):
        if n == page:
            links.append(f'<strong aria-current="page">{page}</strong>')
        elif n in (1, last) or abs(n-page) <= 2:
            links.append(anchor(n, n))
        elif abs(n-page) == 3:
            links.append("…")
    if page < last:
        links.append(anchor(page+1, "Next"))
    return '<nav class="catalog-pages" aria-label="Product pages">' + " ".join(links) + "</nav>"


def catalog_filter(data):
    listing = data["listing"]
    fields = listing["filters"]
    options = "".join(f'<option value="{esc(category_key(c))}"'
                      f'{" selected" if fields.get("group") == category_key(c) else ""}>{esc(c["name"])}</option>'
                      for c in data["collections"])
    status = "Minimum price exceeds maximum price." if listing["invalid_range"] else (
        f'{listing["total"]} result{"s" if listing["total"] != 1 else ""}')
    return (f'<form method="get" action="./" class="catalog-search"><div class="filter-fields">'
            f'<label>Search flowers<input type="search" name="q" maxlength="200" value="{esc(fields.get("q"))}" '
            'id="flower-search" placeholder="Name, description or SKU"></label>'
            '<label>Collection<select name="group"><option value="">All collections</option>' + options + '</select></label>'
            f'<label>Minimum price ($)<input type="number" name="min" min="0" step=".01" value="{esc(fields.get("min"))}"></label>'
            f'<label>Maximum price ($)<input type="number" name="max" min="0" step=".01" value="{esc(fields.get("max"))}"></label>'
            f'<label><input type="checkbox" name="available" value="1"{" checked" if "available" in fields else ""}> Hide sold-out items</label>'
            '<button type="submit">Search flowers</button><a href="./">Clear filters</a>'
            f'</div><p role="status">{status}</p></form>')


def category_memberships(collections):
    parents = {category_key(c): category_parent(c) for c in collections}

    def keys_for(product):
        keys = set()
        for category in collections:
            if belongs_to_category(product, category):
                key = category_key(category)
                while key and key not in keys:
                    keys.add(key)
                    key = parents.get(key)
        return keys

    return keys_for


def search_words(row):
    return " ".join(row.get(k, "") for k in ("title", "subtitle", "sku", "description"))


def product_card(path, row):
    return (f'<article class="product-card"><a href="{esc(relative(path, url_for("products", row)))}">'
            f'{image(path, row, card=True)}<div><h3>{esc(row["title"])}</h3>'
            f'<p>{esc(listing_price(row))}{" · Sold out" if row["availability"] == "sold-out" else ""}</p></div></a></article>')


def directory(path, data, *, indexed=False):
    blocks, jumps = [], []
    for kind, label, shortcut in (("town", "Towns and communities", "Towns"),
                                  ("facility", "Facilities and venues", "Facilities"),
                                  ("zip", "ZIP codes", "ZIP codes")):
        rows = [r for r in data["areas"] if (r.get("kind") or "town") == kind]
        if rows:
            anchor = ""
            if indexed:
                rows.sort(key=lambda row: row["name"].casefold())
                anchor = f' id="delivery-{kind}"'
                jumps.append(f'<a href="#delivery-{kind}">{shortcut}</a>')
            blocks.append(f'<section{anchor}><h2>{label}</h2>{chips(path, "areas", rows)}</section>')
    if len(jumps) > 1:
        blocks.insert(0, '<nav aria-label="Delivery directory">' + "".join(jumps) + '</nav>')
    return "".join(blocks)


def area_selection(path, data, area=None):
    category = next((c for c in data["collections"] if c.get("id") == (area or {}).get("collection_id")
                     and c.get("id")), None)
    rows = [p for p in data["products"] if p["availability"] != "sold-out"]
    if category:
        memberships = category_memberships(data["collections"])
        rows = [p for p in rows if category_key(category) in memberships(p)]
    selected = featured_products(rows, data["shop"].get("featured_order", "manual"))[:4]
    if category and len(selected) < 4:
        selected = (selected + [row for row in rows if row not in selected])[:4]
    if not selected:
        return ""
    title = category["name"] if category else "Featured arrangements"
    return f'<section><h2>{esc(title)}</h2>{products(path, selected)}</section>'


def site_index(path, data, preview):
    shop = data["shop"]
    links = [link(path, "/", "Home"), link(path, "/catalog/", "Shop flowers"),
             link(path, "/contact/", "Contact & hours"), link(path, "/delivery/", "Delivery locations")]
    if shop["about"]:
        links.append(link(path, "/about/", "Our story"))
    if shop.get("consultations"):
        links.append(link(path, "/request-a-consultation/", "Request a consultation"))
    if shop.get("portfolio_url"):
        links.append(external(shop["portfolio_url"], "Wedding gallery"))
    if not preview:
        links.append(link(path, "/checkout/", "Cart"))
        if shop.get("order_history"):
            links.append(link(path, "/customer/account/", "My orders"))
    links.extend(link(path, f"/policies/{k}/", v) for k, v in POLICIES.items() if shop[k])
    body = heading("Site map") + '<nav aria-label="Shop pages">' + " ".join(links) + "</nav>"
    for key, label in (("pages", "More from the shop"), ("locations", "Our shops"), ("collections", "Collections"),
                       ("areas", "Delivery destinations"), ("products", "Arrangements")):
        if data[key]:
            body += f'<section><h2>{label}</h2>{chips(path, key, data[key])}</section>'
    return body


def online_orderable(product):
    # Existing "call" items accept orders subject to confirmation.
    return (product["availability"] in ("available", "call") and not product["order_url"]
            and (product["price_cents"] is not None or bool(product["sizes"])))


def price_choices(item):
    """Keep the catalog's size indexes and offer a distinct base price only once."""
    sizes = [(i, option["name"], int(option["price"].replace(".", ""))) for i, option in enumerate(item["sizes"])]
    if item["price_cents"] is not None and not any(
        cents == item["price_cents"]
        for _, label, cents in sizes
    ):
        sizes.insert(0, (-1, "", item["price_cents"]))
    return sizes


AS_SHOWN = re.compile(r"\bas[ \t-]+shown\b", re.I)


def pictured_choice(item, choices):
    """Prefer the florist's explicit size, otherwise recognize one unambiguous label."""
    marked = [c for c in choices if c[0] >= 0 and item["sizes"][c[0]].get("pictured")]
    matches = marked or [c for c in choices if AS_SHOWN.search(c[1])]
    return matches[0] if len(matches) == 1 else None


def listing_price(item):
    """Display the least expensive actual option without changing checkout indexes."""
    choices = price_choices(item)
    if not choices:
        return price(None)
    _, label, cents = min(choices, key=lambda option: option[2])
    if all(amount == cents for _, _, amount in choices):
        return price(cents)
    result = f"From {price(cents)} · {label or 'Standard'}"
    shown = pictured_choice(item, choices)
    if shown and shown[2] != cents:
        label = re.sub(r"(?i)\(as[ \t-]+shown\)", "", shown[1])
        label = AS_SHOWN.sub("", label).strip(" —–-·,")
        if label.startswith("(") and label.endswith(")"):
            label = label[1:-1].strip()
        result += f" · As shown {price(shown[2])}"
        if label:
            result += " · " + label
    return result


def availability_text(item):
    return {"available": "Available", "sold-out": "Sold out", "call-only": "Contact the shop to order",
            "call": "Order subject to availability" if online_orderable(item) else "Call for availability"}[item["availability"]]


def purchase_options(item):
    return "".join(f'<option value="{idx}" data-variant="{esc(label)}" data-cents="{cents}">'
                   f'{esc(label or "Standard")} · {esc(price(cents))}</option>' for idx, label, cents in price_choices(item))


def shop_action(shop, item, preview, products=()):
    if item.get("availability") == "sold-out":
        return ""
    if item["availability"] == "call-only":
        return phone(shop["phone"], css="button") or email(shop["email"])
    contact = external(item.get("order_url") or shop["order_url"], "Order online", css="button") or phone(shop["phone"], css="button") or email(shop["email"])
    if preview or not online_orderable(item):
        return contact
    candidates = {row["slug"]: row for row in products}
    addons = [candidates[slug] for slug in item.get("addon_products", []) if slug in candidates
              and online_orderable(candidates[slug]) and candidates[slug]["price_cents"] is not None]
    extras = (f'<fieldset><legend>{esc(item.get("addon_label") or "Add something extra")}</legend>' + "".join(
        f'<label><input type="checkbox" data-storefront-addon data-product="{esc(row["slug"])}" '
        f'data-name="{esc(row["title"])}" data-cents="{row["price_cents"]}"> '
        f'{esc(row["title"])} · {esc(price(row["price_cents"]))}</label>' for row in addons) + "</fieldset>") if addons else ""
    selected = ""
    choices = price_choices(item)
    if len(choices) > 1:
        _, label, amount = choices[0]
        selected = f'<output data-selected-price aria-live="polite">{esc(label or "Standard")} · {price(amount)}</output>'
    policy = "".join(f'<p class="flower-policy">{esc(note)}</p>' for note in item.get("_policies", []))
    return policy + (f'<form data-storefront-add data-product="{esc(item["slug"])}" data-name="{esc(item["title"])}">'
            f'<label>Size <select name="size">{purchase_options(item)}</select></label>{selected}'
            + extras +
            '<label>Quantity <input name="quantity" type="number" min="1" max="25" value="1" required></label>'
            '<button class="button" type="submit">Add to cart</button>'
            '<p data-cart-message role="status" aria-live="polite"></p></form>' + contact)


def heading(text, extra=""):
    return f'<header class="section-heading"><h1>{esc(text)}</h1>{paragraphs(extra)}</header>'


def json_script(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def product_images(base, item):
    photos = [item.get("photo")] + [row.get("photo") for row in item.get("gallery", [])]
    return [base + "/assets/" + name for name in dict.fromkeys(photos) if ASSET.fullmatch(name or "")]


def sitemap_xml(base, pages, modified):
    entries = ['<?xml version="1.0" encoding="UTF-8"?>\n',
               '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
               'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">']
    for path, (section, item) in pages.items():
        if path in PRIVATE_PAGES:
            continue
        entries.append(f"<url><loc>{esc(base + path)}</loc>")
        if modified.get(path):
            entries.append(f"<lastmod>{esc(modified[path])}</lastmod>")
        if section in ("products", "locations", "pages"):
            for url in product_images(base, item):
                entries.append(f"<image:image><image:loc>{esc(url)}</image:loc></image:image>")
        entries.append("</url>")
    return "".join(entries) + "</urlset>"


def listing_path(data, path):
    page = data.get("listing", {}).get("number", 1)
    return path + (f"?page={page}" if page > 1 else "")


def structured(data, path, section, item, *, title="", description=""):
    shop = data["shop"]
    base = outside(shop["website_url"]).rstrip("/")
    if not base:
        return ""
    organization = {"@id": base + "/#organization"}
    website = {"@id": base + "/#website"}
    if section == "products":
        value = {"@context": "https://schema.org", "@type": "Product", "name": item["title"],
                 "url": base + path, "description": item["description"] or description}
        if item["sku"]:
            value["sku"] = item["sku"]
        images = product_images(base, item)
        if images:
            value["image"] = images[0] if len(images) == 1 else images
        if item["availability"] in ("available", "sold-out") and not item["order_url"]:
            stock = "InStock" if item["availability"] == "available" else "OutOfStock"
            offers = [{"@type": "Offer", "priceCurrency": "USD", "price": f"{cents / 100:.2f}",
                       "url": base + path, "availability": "https://schema.org/" + stock,
                       "name": label or item["title"]} for _, label, cents in price_choices(item)]
            if offers:
                value["offers"] = offers[0] if len(offers) == 1 else offers
    elif section in ("locations", "home"):
        def location(row):
            images = product_images(base, row)
            return {**({"image": images} if images else {}),
                    **({"specialOpeningHoursSpecification": row["_special"]} if row.get("_special") else {}),
                    **({"openingHoursSpecification": weekly_hours(row["weekly_hours"])} if row.get("weekly_hours") else {}),
                    **({"hasMap": directions_url(row)} if row.get("map_mode") != "off" and row.get("address") and row.get("city") else {}),
                    **({"sameAs": [outside(row["profile_url"])]} if outside(row.get("profile_url", "")) else {}),
                    "@type": "Florist", "branchOf": organization, "@id": base + url_for("locations", row) + "#florist", "name": row["name"],
                    "url": base + url_for("locations", row), "telephone": row["phone"] or shop["phone"],
                    **({"description": row["description"]} if row.get("description") else {}),
                    "address": {"@type": "PostalAddress", "streetAddress": row["address"], "addressLocality": row["city"],
                                "addressRegion": row["region"], "postalCode": row["zip"], "addressCountry": "US"}}
        if item:
            value = {"@context": "https://schema.org", **location(item)}
        else:
            business = {**organization, "@type": "Organization", "name": shop["name"], "url": base + "/"}
            if ASSET.fullmatch(shop.get("logo") or ""):
                business["logo"] = base + "/assets/" + shop["logo"]
            profiles = [outside(shop.get(key, "")) for key in ("instagram", "facebook", "pinterest")]
            if any(profiles):
                business["sameAs"] = list(dict.fromkeys(filter(None, profiles)))
            site = {**website, "@type": "WebSite", "name": shop["name"], "url": base + "/", "publisher": organization}
            value = {"@context": "https://schema.org", "@graph": [site, business, *map(location, data["locations"])]}
    elif section in ("catalog", "collections", "delivery"):
        kind = "areas" if section == "delivery" else "products"
        start = (data.get("listing", {}).get("number", 1) - 1) * PAGE_SIZE
        entries = [{"@type": "ListItem", "position": position, "url": base + url_for(kind, row),
                    "name": row.get("title") or row.get("name")} for position, row in enumerate(data[kind], start + 1)]
        value = {"@context": "https://schema.org", "@type": "CollectionPage", "isPartOf": website,
                 "url": base + listing_path(data, path), "mainEntity": {"@type": "ItemList", "itemListElement": entries}}
    elif section == "areas":
        value = {"@context": "https://schema.org", "@type": "Service", "serviceType": "Flower delivery",
                 "url": base + path, "provider": organization,
                 "areaServed": delivery_destination(item)}
    elif section in ("about", "contact"):
        value = {"@context": "https://schema.org", "@type": "AboutPage" if section == "about" else "ContactPage",
                 "url": base + path, "isPartOf": website, "about": organization}
    else:
        return ""
    if section in ("catalog", "collections", "delivery", "areas", "about", "contact"):
        if title:
            value["name"] = title
        if description:
            value["description"] = description
    return f'<script type="application/ld+json">{json_script(value)}</script>'


def search_description(text):
    text = " ".join(text.split())
    if len(text) <= 160:
        return text
    excerpt = text[:160]
    stop = max(excerpt.rfind(end) for end in (". ", "! ", "? "))
    if stop >= 75:
        return excerpt[:stop + 1]
    return excerpt[:159].rsplit(" ", 1)[0].rstrip(",. –-") + "…"


def place_name(city, region):
    if not city or not region or city.casefold().endswith(", " + region.casefold()):
        return city
    return f"{city}, {region}"


def shop_locality(data):
    """Only use public branches. Don't pick an arbitrary city for a multi-city shop."""
    places = {}
    for row in data["locations"]:
        place = place_name(row["city"], row.get("region"))
        if place:
            places.setdefault(place.casefold(), place)
    return " and ".join(places.values()) if len(places) <= 2 else ""


def delivery_destination(item):
    if item.get("kind") == "facility":
        return item["name"]
    if item.get("kind") == "zip" and re.fullmatch(r"\d{5}", item["name"]):
        return "ZIP code " + item["name"]
    return place_name(item["name"], item["region"])


def delivery_heading(item):
    preposition = "to" if item.get("kind") in ("facility", "zip") else "in"
    return f"Flower delivery {preposition} {delivery_destination(item)}"


def search_title(data, section, item, title, place):
    name = data["shop"]["name"]
    if section == "home":
        local = f"{place} Florist | {name}"
        return local if place and place.casefold() not in name.casefold() and len(local) <= 65 else name
    if section == "collections" and sum(row["name"] == title for row in data["collections"]) > 1:
        parent = next((row for row in data["collections"] if category_key(row) == category_parent(item)), None)
        if parent:
            title = f'{title} | {parent["name"]}'
    if title == name or title == f"About {name}":
        return title
    branded = f"{title} | {name}"
    if section in ("products", "collections", "pages", "catalog", "locations") and place:
        local = f"{title} in {place} | {name}"
        cities = [item["city"]] if section == "locations" else [row["city"] for row in data["locations"]]
        if len(local) <= 65 and not any(city and city.casefold() in title.casefold() for city in cities):
            return local
    if section == "areas" and len(branded) > 65:
        return title if len(title) <= 65 else item["name"] + " | Flower delivery"
    return branded


def metadata(data, section, item, title, description):
    shop = data["shop"]
    meta = shop if section == "home" else item if isinstance(item, dict) else {}
    name = shop["name"]
    place = place_name(item["city"], item.get("region")) if section == "locations" else shop_locality(data)
    local = f" in {place}" if place else ""
    page_title = meta.get("seo_title") or search_title(data, section, item, title, place)
    if meta.get("seo_description"):
        return page_title, meta["seo_description"]
    if section == "products":
        options = ", ".join(size["name"] for size in item["sizes"])
        details = description or item["subtitle"] or (f"Sizes include {options}." if options else "")
        status = availability_text(item) + ". " if item["availability"] != "available" else ""
        description = f"{status}{title} from {name}{local}. {listing_price(item)}. {details}"
    elif section == "collections":
        description = f"Explore the {title} collection from {name}{local}. {description}"
    elif section == "areas":
        details = description or "Contact the shop to confirm delivery timing and fees."
        description = f"{title} from {name}. {details}"
    elif section == "catalog":
        description = f"Browse flowers and arrangements from {name}{local}. Explore collections, sizes and prices."
    elif section == "delivery":
        # The policy page also displays shop["delivery"]. Describe the directory separately.
        description = f"Explore flower delivery areas served by {name}{local}. Find local delivery details and contact the shop."
    if not description:
        if section == "locations":
            address = ", ".join(filter(None, (item["address"], item["city"], item["region"], item["zip"])))
            description = " ".join(filter(None, (title, address, item["phone"] or shop["phone"])))
        elif section == "home":
            description = f"Explore local flower arrangements from {name}{local}."
        elif section == "contact":
            description = f"Contact {name}{local} for store hours, directions and help with an order."
        elif section == "consultation":
            description = f"Request a wedding or event consultation with {name}{local}."
        else:
            description = f"{page_title}. Explore flowers from {name}{local}."
    return page_title, search_description(description)


def search_records(data):
    """Build the same snippets as render(), without rendering every page or loading a theme."""
    seen = {}
    records = {}
    for section in ("shop", *PREFIXES):
        for row in ([data["shop"]] if section == "shop" else data[section]):
            name = row.get("title") or row.get("name")
            if section == "shop":
                path = "/"
                values = metadata(data, "home", None, row.get("headline") or name, row["intro"])
            else:
                path = url_for(section, row)
                title = delivery_heading(row) if section == "areas" else name
                values = metadata(data, section, row, title, row["description"])
            messages, suggestions = [], []
            records[path] = {"section": section, "path": path, "name": name,
                             "snippet": dict(zip(("title", "description"), values)),
                             "automatic": {"title": not row.get("seo_title"), "description": not row.get("seo_description")},
                             "messages": messages, "suggestions": suggestions}
            def compare(label, text):
                key = (label, " ".join(text.casefold().split()))
                if not key[1]:
                    return
                other = seen.setdefault(key, path)
                if path != other:
                    messages.append(f"Same {label} as {other}. Check what makes each page distinct.")

            compare("search title", values[0])
            compare("search description", values[1])
            if len(values[0]) > 65:
                suggestions.append(f"Long title ({len(values[0])} characters). Put identifying details first.")
            if len(values[1]) > 160:
                suggestions.append("A long description may be shortened in search results.")
            elif len(values[1]) < 50:
                suggestions.append("A short description leaves room for more helpful details.")
            if section == "areas":
                details = row["description"]
                if len(details.split()) < 12:
                    messages.append(f"Check coverage and add specific local delivery details for {name}.")
                if details:
                    normalized = re.sub(re.escape(name), "{place}", details, flags=re.I)
                    compare("delivery instructions apart from the destination", re.sub(r"\b[0-9]{5}\b", "{zip}", normalized))
            if section == "products":
                compare("product name", name)
                if (sum(bool(AS_SHOWN.search(size["name"])) for size in row["sizes"]) > 1
                        and not any(size.get("pictured") for size in row["sizes"])):
                    messages.append("Multiple sizes say As shown. Select one pictured size to show its price.")
                if not row.get("photo"):
                    messages.append(f"Add a photo for {name} so shoppers can see the arrangement.")
                if not any(belongs_to_category(row, group) for group in data["collections"]):
                    messages.append(f"{name} has no visible collection. Check its catalog links.")
                if row["availability"] == "available" and not row["order_url"] and not price_choices(row):
                    messages.append(f"Check the online price for {name}.")
                if row.get("checkout_addon") and not online_orderable(row):
                    messages.append(f"{name} cannot currently be purchased as a checkout add-on.")
                if len(row["description"].split()) < 6:
                    suggestions.append("Describe the flowers, colors or size to help shoppers compare arrangements.")
    return records


def search_review(data, published, draft):
    previous = search_records(published) if published else {}
    indices = {url_for(section, row): i for section in PREFIXES for i, row in enumerate(draft[section])}
    result = []
    for path, row in search_records(data).items():
        prior = previous.pop(path, None)
        hints = row["messages"] or row["suggestions"]
        changed = not prior or prior["snippet"] != row["snippet"]
        status = "New" if not prior else "Changed" if changed else "Existing"
        if prior and not hints and (prior["messages"] or prior["suggestions"]):
            status = "Resolved"
        elif not changed and not hints:
            status = "Unchanged"
        result.append({**row, "index": indices.get(path), "status": status,
                       "published": prior["snippet"] if prior else None})
    for path, row in previous.items():
        redirected = any(entry["old"] == path for entry in data["redirects"])
        result.append({**row, "status": "Removed", "index": None, "published": row["snippet"], "snippet": None,
                       "messages": [] if redirected else ["This page will disappear. Check its old links before publishing."],
                       "suggestions": []})
    return sorted(result, key=lambda row: (row["status"] == "Unchanged", not row["messages"],
                                           row["status"] == "Existing", not row["suggestions"]))


def breadcrumbs(data, section, item, path, title, base):
    if section == "home" or path in PRIVATE_PAGES:
        return "", ""
    trail = [("Home", "/")]
    if section in ("products", "collections"):
        trail.append(("Shop flowers", "/catalog/"))
        if section == "products":
            groups = data["collections"]
            ids = item.get("category_ids", [])
            primary = next((row for row in groups if ids and row.get("id") == ids[0]), None)
            if not primary:
                primary = next((row for row in groups if belongs_to_category(item, row)
                                and row["name"].casefold() == item["collection"].casefold()), None)
            if primary:
                trail.append((primary["name"], url_for("collections", primary)))
    elif section == "areas":
        trail.append(("Flower delivery", "/delivery/"))
    trail.append((title, listing_path(data, path)))
    links = [link(path, target, label) for label, target in trail[:-1]]
    links.append(f'<span aria-current="page">{esc(title)}</span>')
    nav = '<nav class="shop-trail" aria-label="Breadcrumb">' + " / ".join(links) + "</nav>"
    if not base:
        return nav, ""
    schema = {"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "name": label, "position": index, "item": base + target}
        for index, (label, target) in enumerate(trail, 1)]}
    return nav, f'<script type="application/ld+json">{json_script(schema)}</script>'


def checkout_address(prefix, label, purpose):
    parts = (("street", "Street address", "address-line1", 160),
             ("unit", "Unit # (optional)", "address-line2", 50),
             ("city", "City", "address-level2", 80),
             ("state", "State", "address-level1", 60),
             ("postal", "ZIP code", "postal-code", 20),
             ("country", "Country (optional)", "country-name", 60))
    if purpose == "billing":
        parts = (("street", "Street address", "address-line1", 30),
                 ("unit", "Unit # (optional)", "address-line2", 30),
                 ("city", "City", "address-level2", 30),
                 ("state", "State", "address-level1", 20),
                 ("postal", "ZIP code", "postal-code", 10),
                 ("country", "Country code (optional; US if blank)", "country", 2))
    fields = []
    for key, caption, token, limit in parts:
        required = " required" if purpose == "billing" and key not in ("unit", "country") else ""
        fields.append(f'<label>{caption} <input name="{prefix}_{key}" data-part="{key}" '
                      f'autocomplete="section-{prefix} {purpose} {token}" maxlength="{limit}"{required}></label>')
        if key == "street":
            fields.append(f'<div data-address-options aria-label="{label} suggestions" role="group" hidden></div>')
    return f'<fieldset data-checkout-address="{prefix}"><legend>{label}</legend>{"".join(fields)}</fieldset>'


CARD_BRANDS = ("Visa", "Mastercard", "American Express", "Discover")


@cache
def payment_marks_template():
    source = STYLE.with_name("storefront-payment-marks.html").read_text(encoding="utf-8")
    return Environment(autoescape=True).from_string(source)


def payment_methods(shop):
    return list(dict.fromkeys(x.strip() for x in shop.get("footer_payments", "").split(",") if x.strip()))


def checkout_payment(shop, path):
    names = {name.lower().replace(" ", ""): name for name in CARD_BRANDS}
    names["amex"] = "American Express"
    cards = []
    for method in payment_methods(shop) or CARD_BRANDS:
        card = names.get(re.sub(r"[ -]", "", method.lower()))
        if card and card not in cards:
            cards.append(card)
    marks = payment_marks_template().render(methods=cards, group="checkout")
    logos = f'<ul class="payment-cards" aria-label="Card brands">{marks}</ul>' if cards else ""
    logo = image(path, {"photo": shop.get("logo", "")}, lazy=False)
    template = STYLE.with_name("storefront-payment.html").read_text(encoding="utf-8")
    return template.format(logo=logo, name=esc(shop["name"]), logos=logos)


def checkout_addon_candidates(data):
    """Offer only checked products that can be purchased on this storefront."""
    return [row for row in data["products"]
            if row.get("checkout_addon") is True and row.get("listed", True) is True
            and online_orderable(row)]


def checkout_addons(data, path):
    """Offer the published products selected by the checkout add-on checkboxes."""
    cards = []
    for row in checkout_addon_candidates(data):
        title_id = "checkout-addon-" + row["slug"]
        photo = image(path, row)
        cards.append(
            f'<article class="checkout-addon-card"><div class="checkout-addon-photo">{photo}'
            f'<span class="checkout-addon-photo-placeholder" aria-hidden="true"{" hidden" if photo else ""}>No photo</span>'
            '</div><div class="checkout-addon-body">'
            f'<h3 id="{esc(title_id)}">{link(path, url_for("products", row), row["title"])}</h3>'
            f'<form data-storefront-add data-checkout-addon data-product="{esc(row["slug"])}" '
            f'data-name="{esc(row["title"])}" aria-labelledby="{esc(title_id)}">'
            f'<label class="checkout-addon-size">Size <select name="size">{purchase_options(row)}</select></label>'
            '<label class="checkout-addon-quantity">Quantity <input name="quantity" type="number" min="1" max="25" value="1" required></label>'
            f'<button class="button" type="submit" aria-label="{esc("Add " + row["title"] + " to cart")}">Add to cart</button>'
            '<p data-cart-message role="status" aria-live="polite"></p></form></div></article>')
    if not cards:
        return ""
    return ('<section class="checkout-addons" data-checkout-addons aria-labelledby="checkout-addons-heading">'
            '<h2 id="checkout-addons-heading">Add something extra</h2><p>Choose an extra for your order.</p>'
            '<div class="checkout-addon-grid">' + "".join(cards) + '</div></section>')


def review_choice(shop):
    options = ""
    if shop.get("review_email"):
        options += '<option value="email">Email me once</option>'
    if shop.get("review_sms"):
        options += '<option value="sms">Text me once (message and data rates may apply, reply STOP to opt out)</option>'
    return ('<label>May we ask you for a review after fulfillment? Optional'
            '<select name="review_consent"><option value="">No request</option>' + options +
            '</select></label>') if options else ""


def checkout_view(data, path, *, demo=False):
    number = data["shop"].get("phone") or next((row["phone"] for row in data["locations"] if row.get("phone")), "")
    contact = phone(number) or link(path, "/contact/", "Contact the shop")
    occasion_options = "".join(f'<option value="{esc(name)}">{esc(name)}</option>' for name in order_occasions.OCCASION_CHOICES)
    photos = {row["slug"]: {"photo": row["photo"], "photo_alt": row.get("photo_alt") or row["title"]}
              for row in data["products"] if ASSET.fullmatch(row.get("photo", ""))}
    return f"""<script type="application/json" data-checkout-product-images>{json_script(photos)}</script>
<div class="checkout-grid">
<section class="checkout-summary" aria-labelledby="checkout-summary-heading" tabindex="0">
<h2 id="checkout-summary-heading">Your cart</h2>
<div data-cart-lines role="region" aria-label="Items in your cart" tabindex="0"></div>
<div class="checkout-summary-totals"><p><strong data-cart-total></strong></p>
<div data-checkout-estimate hidden>
<dl class="checkout-totals" aria-live="polite">
<div><dt>Delivery fee</dt><dd data-estimate-delivery>—</dd></div>
<div data-estimate-wire-fee hidden><dt>Wire-Out service fee</dt><dd data-estimate-wire>—</dd></div>
<div data-estimate-card-fee hidden><dt>Card fee</dt><dd data-estimate-fee>—</dd></div>
<div><dt>Estimated tax</dt><dd data-estimate-tax>—</dd></div>
<div><dt>Estimated total</dt><dd data-estimate-total>—</dd></div>
</dl>
<button type="button" data-calculate-total>Calculate total</button>
<p role="status" data-estimate-status></p>
</div>
</div>
<p class="checkout-summary-note">{"This demo uses fictional contacts. No payment, delivery or email will be sent." if demo else "The shop must accept your order. If it declines your order, your payment will be reversed."}</p>
<noscript><p>Enable JavaScript or call the shop to place your order.</p></noscript></section>
<div class="checkout-details">{checkout_addons(data, path)}
<form data-storefront-checkout>
<h2>Order details</h2>
<fieldset><legend>Your contact details</legend>
<label>Name <input name="name" autocomplete="name" maxlength="120" required></label>
<label>Email <input name="email" type="email" autocomplete="email" maxlength="254" required></label>
<label>Phone <input name="phone" type="tel" autocomplete="tel" maxlength="40" required></label>
{review_choice(data["shop"])}
{checkout_address("billing", "Billing address", "billing")}
</fieldset>
<fieldset><legend>Pickup or delivery</legend>
<label data-web-location hidden>Store <select name="location_id" disabled></select></label>
<label>Method <select name="fulfillment"><option value="pickup">Pickup</option><option value="delivery">Delivery</option></select></label>
<label data-date-label>Requested date <input name="date" type="date" required></label>
<div data-schedule-calendar hidden></div><p data-schedule-message hidden></p>
<label data-pickup>Requested pickup time <input name="time" type="time" required></label>
<div data-delivery hidden>
<label>Recipient name <input name="recipient" maxlength="120"></label>
<label>Recipient phone <input name="recipient_phone" type="tel" maxlength="40"></label>
{checkout_address("recipient", "Recipient address", "shipping")}
</div>
<label>Occasion (optional) <select name="occasion"><option value="">Choose occasion</option>{occasion_options}</select></label>
<label>Card message (optional) <textarea name="message" maxlength="500"></textarea></label>
<label>Instructions (optional) <textarea name="instructions" maxlength="500"></textarea></label>
</fieldset>
<fieldset data-order-ack hidden></fieldset>
<button class="button" type="submit" disabled>Checkout</button>
<p>Questions about your order? {contact}</p>
<p role="status" data-checkout-status aria-live="polite"></p>
</form></div></div>
{"" if demo else checkout_payment(data["shop"], path)}"""


def featured_products(products, order="manual"):
    selected = [row for row in products if row["featured"]]
    if not selected:
        return products[:6]
    if order == "random":
        import random
        return random.sample(selected, min(len(selected), 12))
    return sorted(selected, key=lambda row: (not bool(row.get("featured_position")),
                  int(row["featured_position"]) if row.get("featured_position") else 0,
                  not bool(row.get('featured_sequence')),
                  int(row['featured_sequence']) if row.get('featured_sequence') else 0))[:12]


def content(data, path, section, item, *, preview=False, bloom=False, demo=False):
    shop = data["shop"]
    if section == "home":
        featured = featured_products(data["products"], shop.get("featured_order", "manual"))
        title = shop["headline"] or shop["name"]
        body = ('<section class="hero"><div class="hero-copy">' + heading(title, shop["intro"])
                + link(path, "/catalog/", "Browse flowers", css="button") + "</div>"
                + image(path, shop, lazy=False) + "</section>")
        if featured:
            body += "<section><h2>Featured arrangements</h2>" + products(path, featured[:12]) + "</section>"
        if data["collections"]:
            body += "<section><h2>Shop by collection</h2>" + collection_tree(path, data["collections"]) + "</section>"
        if data["locations"]:
            body += "<section><h2>Visit the shop</h2>" + addresses(data, path) + "</section>"
        return title, shop["intro"], body
    if section == "catalog":
        return "Shop flowers", shop["intro"], (heading("Shop flowers")
                + catalog_filter(data) + collection_tree(path, data["collections"])
                + products(path, data["products"]))
    if section == "sitemap":
        return "Site map", "", site_index(path, data, preview)
    if section == "consultation":
        title = "Request a consultation"
        return title, "", (heading(title, "Tell us about your wedding or event. The shop will follow up to discuss availability.")
                           + visitor_form(path, "consultation", preview))
    if section == "history":
        return "My orders", "", (heading("My orders", "Use the email address you ordered with to see up to 100 recent order summaries.")
                                 + visitor_form(path, "code", preview))
    if section == "checkout":
        return "Your cart", "", ('<header class="section-heading"><h1 id="order-confirmation-heading" tabindex="-1">Your cart</h1></header>'
            + '<div data-checkout-entry>' + checkout_view(data, path, demo=demo)
            + '</div><section data-order-confirmation class="order-confirmation" hidden aria-labelledby="order-confirmation-heading">'
            + '<p data-confirmation-message role="status"></p><div data-confirmation-details></div>'
            + '<div class="confirmation-actions"><button type="button" class="button" data-print-receipt disabled>Print receipt</button>'
            + ('' if demo else '<button type="button" class="button" data-email-receipt disabled>Email receipt</button>')
            + link(path, "/catalog/", "Continue shopping") + '</div><p role="status" data-receipt-status></p></section>')
    if section == "collections":
        rows = data["products"]
        return item["name"], item["description"], (heading(item["name"], item["description"])
                + collection_tree(path, data["collections"], category_key(item)) + products(path, rows))
    if section == "products":
        sizes = "".join(f'<li>{esc(row["name"])} <strong>${esc(row["price"])}</strong></li>' for row in item["sizes"])
        body = (f'<article class="product-detail">{image(path, item, lazy=False)}<div>{heading(item["title"], item["subtitle"])}'
                f'<p class="price">{esc(listing_price(item))}</p><p>{esc(availability_text(item))}</p>'
                f'{paragraphs(item["description"])}' + (f'<h2>Sizes</h2><ul class="sizes">{sizes}</ul>' if sizes else "") +
                f'{shop_action(shop, item, preview, data["products"])}</div></article>')
        return item["title"], item["description"], body + gallery(path, item)
    if section == "delivery":
        return "Flower delivery", shop["delivery"], (page_heading("Flower delivery", shop, "delivery")
                + directory(path, data, indexed=bloom) + area_selection(path, data))
    if section == "areas":
        title = delivery_heading(item)
        zips = f'<p>ZIP codes served: {esc(item["zips"])}</p>' if item["zips"] else ""
        return title, item["description"], (heading(title, item["description"]) + zips
                + link(path, "/catalog/", "Browse flowers", css="button") + town_details(data, path, item)
                + area_selection(path, data, item) + town_maps(data, item)
                + '<p>' + link(path, "/delivery/", "All delivery locations") + '</p>')
    if section == "contact":
        return "Contact & hours", "", (heading("Contact & hours") + f'<p>{phone(shop["phone"])} {email(shop["email"])}</p>' + addresses(data, path)
                + ('<h2>Message the shop</h2>' + visitor_form(path, "contact", preview) if shop.get("contact_form") else ""))
    if section == "locations":
        pin = store_map(item)
        details = location_details(dict(item, directions_url="") if pin else item)
        intro = heading(item["name"], item["description"]) + details
        town = next((a for a in data["areas"] if a["slug"] == item.get("delivery_slug")), None)
        if town:
            intro += link(path, url_for("areas", town), "Order flowers for " + town["name"], css="button")
        if outside(item.get("profile_url", "")):
            intro += external(item["profile_url"], "View our business profile")
        photos = ""
        if item.get("photo") or item.get("gallery"):
            photos = '<div class="branch-photos">' + image(path, item) + gallery(path, item) + '</div>'
        return item["name"], item["description"], page_intro(intro, pin, bloom=bloom) + photos
    if section == "about":
        title = "About " + shop["name"]
        intro = page_heading(title, shop, "about")
        return title, shop["about"], page_intro(intro, gallery(path, shop), bloom=bloom)
    if section == "policy":
        title = POLICIES[item]
        return title, shop[item], page_heading(title, shop, item)
    intro = page_heading(item["title"], item, "description")
    photo = image(path, item, lazy=False)
    actions = external(item["link_url"], item["link_label"] or "Learn more", css="button")
    if item.get("consultation_link") and shop.get("consultations"):
        actions += link(path, "/request-a-consultation/", "Request a consultation", css="button")
    body = page_intro(intro, photo, bloom=bloom, actions=actions)
    return item["title"], item["description"], body + gallery(path, item) + related_links(data, path, item)


def footer_resources(context, path):
    shop, urls = context["shop"], context["urls"]
    links = {"contact": ("Contact Us", urls["contact"]), "sitemap": ("Sitemap", relative(path, "/sitemap/")),
             "search": ("Search", urls["catalog"] + ("" if context["preview"] else "#flower-search")),
             "catalog": ("Shop flowers", urls["catalog"]),
             "delivery": ("Delivery areas", urls["delivery"])}
    if not context["preview"]:
        links["cart"] = ("Shopping Cart", urls["checkout"])
        if shop.get("order_history"):
            links["history"] = ("Customer orders", urls["history"])
    if shop.get("about"):
        links["about"] = ("About us", urls["about"])
    if context["bloom"]["weddings"]:
        links["weddings"] = ("Weddings", context["bloom"]["weddings"][0]["url"])
    for group in context["collections"]:
        links["group:" + group["category_key"]] = (group["name"], group["url"])
    pages = []
    for page in context["pages"]:
        key = "page:" + page["slug"]
        links[key] = (page["title"], page["url"])
        if "wedding" not in page["title"].lower():
            pages.append(key)
    defaults = ["contact", "cart", "sitemap", "search", "off", "history", *pages, "delivery", "about"]
    seen, result = set(), []
    for index in range(10):
        key = shop.get(f"footer_link_{index+1}") or (defaults[index] if index < len(defaults) else "")
        if key in links:
            label, url = links[key]
            if url not in seen:
                result.append((shop.get(f"footer_label_{index+1}") or label, url))
                seen.add(url)
    return result


def bloom_settings(context):
    """Only resolve destinations from visible storefront content, never raw editor URLs."""
    shop, urls = context["shop"], context["urls"]
    groups, pages = context["collections"], context["pages"]
    def entry(label, url, children=()):
        return dict(label=label, url=url, children=children)

    targets = {key: entry(label, urls[key]) for key, label in (
        ("catalog", "Shop flowers"), ("delivery", "Delivery areas"), ("contact", "Contact & hours"))}
    info = [targets["contact"], targets["delivery"]]
    if shop.get("about"):
        info.insert(0, entry("Our story", urls["about"]))
    weddings = []
    if outside(shop.get("portfolio_url", "")):
        weddings.append(entry("Wedding gallery", shop["portfolio_url"]))
    if shop.get("consultations"):
        weddings.append(entry("Request a consultation", urls["consultation"]))
    for page in pages:
        item = entry(page["title"], page["url"])
        targets["page:" + page["slug"]] = item
        (weddings if "wedding" in page["title"].lower() else info).append(item)
    targets["about"] = entry("About", info[0]["url"], info)
    if weddings:
        targets["weddings"] = entry("Weddings", weddings[0]["url"], weddings)
    for product in context["products"]:
        targets["product:" + product["slug"]] = entry(product["title"], product["url"])
    names = {}
    for group in groups:
        key = "group:" + group["category_key"]
        names.setdefault(group["name"].casefold(), key)
        targets[key] = entry(group["name"], group["url"], [
            entry(child["name"], child["url"]) for child in groups
            if child["parent_key"] == group["category_key"]])
    defaults = [names.get(name) for name in (
        "signature collection", "all occasion bouquets", "sympathy & funeral", "plants")]
    defaults.extend(["weddings", "about", None, None])
    menu = []
    for n, default in enumerate(defaults, 1):
        item = targets.get(shop.get(f"bloom_link_{n}") or default)
        if item:
            menu.append(dict(item, label=shop.get(f"bloom_label_{n}") or item["label"]))
    sections = [shop.get(f"bloom_section_{n}") or key for n, key in enumerate(
        ("intro", "collections", "selection", "story", "visit"), 1)]
    roots = [group for group in groups if not group["parent_key"]]
    by_key = {group["category_key"]: group for group in groups}
    tiles = []
    for index in range(4):
        key = shop.get(f"bloom_tile_{index + 1}")
        tile = by_key.get(key) if key else (roots[index] if index < len(roots) else None)
        if tile and tile not in tiles:
            tiles.append(tile)
    return dict(menu=menu, tiles=tiles, sections=list(dict.fromkeys(sections)), info=info, weddings=weddings,
                target=targets.get(shop.get("bloom_target"), targets["catalog"])["url"])


def design_label(design):
    try:
        return storefront_themes.load(design).label
    except ValueError:
        if design in DESIGNS:
            return DESIGNS[design]["label"]
        raise


def asset_url(path, name, content):
    """Keep references fresh when a proxy extends the browser cache lifetime."""
    digest = sha256(content.encode("utf-8")).hexdigest()[:16]
    return relative(path, "/assets/" + name) + "?v=" + digest


def cart_url(path):
    cart = STYLE.with_name("storefront-cart.js").read_text(encoding="utf-8")
    return asset_url(path, "cart.js", cart)


def schedule_notice(note):
    def day(value):
        when = date.fromisoformat(value)
        return (f'<time datetime="{when.isoformat()}">'
                f'{when:%a, %b} {when.day}</time>')

    dates = day(note["first"])
    if note["first"] != note["last"]:
        dates += " – " + day(note["last"])
    store = f'<span class="flower-notice-store">{esc(note["store"])}</span>' if note["store"] else ""
    hours = f'<span class="flower-notice-hours">{esc(note["hours"])}</span>' if note["hours"] else ""
    message = f'<div class="flower-notice-message">{esc(note["message"])}</div>' if note["message"] else ""
    return (f'<div class="flower-notice" role="note">'
            f'<span class="flower-notice-status">{esc(note["status"])}</span>'
            f'<div class="flower-notice-details">{store}'
            f'<strong class="flower-notice-name">{esc(note["name"])}</strong>'
            f'<div class="flower-notice-dates">{dates}{hours}</div></div>{message}</div>')


def banner_context(slots, shop, path, today, preview_key):
    overrides = shop.get("banners", {})
    key = preview_key if preview_key in slots else storefront_banners.active(slots, overrides, today)
    slot = slots[key]
    replacement = overrides.get(key, {})
    photo = replacement.get("photo", "")
    custom = bool(ASSET.fullmatch(photo))
    asset = "/assets/" + photo if custom else "/assets/theme/" + slot["image"].removeprefix("assets/")
    return {"key": key, "label": slot["label"], "content": slot.get("content", {}),
            "photo_url": relative(path, asset), "custom": custom,
            "photo_alt": (replacement.get("photo_alt") or "") if custom else slot["alt"],
            "focus": replacement.get("focus", "center") if custom else "center"}


def render(data, path, *, preview=False, design="garden", builtin_only=False, query="", demo_bar="", shop_day=None):
    theme = None
    if demo_bar and not builtin_only:
        theme = storefront_themes.load_demo(design)
    elif not builtin_only:
        try:
            theme = storefront_themes.load(design)
        except ValueError:
            pass
    if theme is None and design not in DESIGNS:
        design = "garden"
    if path.startswith("/assets/theme/"):
        return theme.asset("assets/" + path.removeprefix("/assets/theme/")) if theme else None
    shop = data["shop"]
    base = outside(shop["website_url"]).rstrip("/")
    pages = routes(data)
    def core_css():
        return STYLE.read_text(encoding="utf-8") + ("" if theme else DESIGNS[design]["style"])
    if path == "/assets/site.css":
        return core_css(), "text/css"
    if path == "/assets/theme.css":
        return (theme.css(), "text/css") if theme else None
    if path == "/storefront.json":
        # Keep internal editor data and the POS schema away from integrators.
        public = {**data, "shop": {k: v for k, v in shop.items() if k != "banners"},
                  "locations": [{k: v for k, v in row.items() if k not in {"review_store", "review_url"}}
                                           for row in data["locations"]]}
        return json.dumps({"schema_version": 1, "currency": "USD", **public}, ensure_ascii=False), "application/json"
    if path == "/robots.txt":
        return ("User-agent: *\n" + f"Sitemap: {base}/sitemap.xml\n"), "text/plain"
    if path == "/sitemap.xml":
        return sitemap_xml(base, pages, data.get("_modified", {})), "application/xml"
    if path not in pages:
        return None
    section, item = pages[path]
    original = data
    number = 1
    filtered = False
    if section in ("catalog", "collections"):
        data = listing_page(data, section, item, query)
        if data is None:
            return None
        number = data["listing"]["number"]
        filtered = bool(data["listing"]["filters"])
    page_url = base + listing_path(data, path)
    bloom = theme is not None and design == "virginia-heritage" and shop.get("heritage_layout") == "bloom"
    title, description, body = content(data, path, section, item, preview=preview, bloom=bloom, demo=bool(demo_bar))
    meta = shop if section == "home" else item if isinstance(item, dict) else {}
    indexable = not demo_bar and not preview and not filtered and path not in PRIVATE_PAGES
    trail, trail_schema = breadcrumbs(data, section, item, path, title, base if indexable else "")
    title, description = metadata(data, section, item, title, description)
    if number > 1:
        title += f" · Page {number}"
        description = search_description(f"Page {number}. {description}")
    verification = os.getenv("POS_STOREFRONT_GOOGLE_VERIFICATION", "") if indexable and section == "home" else ""
    verify_tag = f'<meta name="google-site-verification" content="{esc(verification)}">' if verification else ""
    canonical = (f'<link rel="canonical" href="{esc(page_url)}"><meta property="og:url" content="{esc(page_url)}">'
                 if base and indexable else "")
    social = ""
    if base and indexable:
        image_name = meta.get("photo") or shop.get("photo") or shop.get("logo") or ""
        image_url = base + "/assets/" + image_name if ASSET.fullmatch(image_name) else ""
        if image_url and (not meta.get("photo") or section == "home"):
            image_url += "?width=640"
        tags = {"og:type": "website", "og:site_name": shop["name"], "og:title": title,
                "og:description": description, "og:image": image_url, "twitter:card": "summary",
                "twitter:title": title, "twitter:description": description, "twitter:image": image_url}
        for key, value in tags.items():
            if value:
                attr = "property" if key.startswith("og:") else "name"
                social += f'<meta {attr}="{key}" content="{esc(value)}">'
    nav = [("/catalog/", "Shop flowers"), ("/delivery/", "Delivery"), ("/contact/", "Contact & hours")]
    if shop["about"]:
        nav.append(("/about/", "About"))
    nav += [(url_for("pages", row), row["title"]) for row in data["pages"][:8]]
    if shop.get("consultations"):
        nav.append(("/request-a-consultation/", "Consultations"))
    if not preview:
        if shop.get("order_history"):
            nav.append(("/customer/account/", "My orders"))
        nav.append(("/checkout/", "Cart"))
    nav_html = " ".join(link(path, target, label) for target, label in nav)
    notices = [link(path, f"/policies/{key}/", label) for key, label in POLICIES.items() if shop[key]]
    notices.append(link(path, "/sitemap/", "Site map"))
    if shop.get("portfolio_url"):
        notices.append(external(shop["portfolio_url"], "Wedding gallery"))
    if shop.get("consultations"):
        notices.append(link(path, "/request-a-consultation/", "Request a consultation"))
    if not preview and shop.get("order_history"):
        notices.append(link(path, "/customer/account/", "My orders"))
    notices += [external(shop[key.lower()], key) for key in ("Instagram", "Facebook", "Pinterest")]
    notices += [link(path, url_for("pages", row), row["title"]) for row in data["pages"][8:]]
    announcement = f'<div class="announcement">{esc(shop["announcement"])}</div>' if shop["announcement"] else ""
    announcement += "".join(schedule_notice(note) for note in data.get("_notices", []))
    preview_note = '<div class="preview">Website preview</div>' if preview else ""
    data_markup = (structured(data, path, section, item, title=title, description=description)
                   + trail_schema if indexable else "")
    scripts = ""
    if not preview:
        scripts = f'<script defer src="{esc(cart_url(path))}"></script>'
    if demo_bar and path == "/checkout/":
        scripts = '<script defer src="/static/live-demo-checkout.js"></script>' + scripts
    elif not preview and path=="/checkout/":
        scripts="".join(f'<script defer src="{esc(relative(path, asset))}"></script>' for asset in ("/assets/cardpointe-tokenizer.js","/assets/storefront-payment.js"))+scripts
    layout = None
    if theme:
        membership = category_memberships(data["collections"])
        def public_row(row, prefix):
            return {**row, "url": relative(path, url_for(prefix, row)),
                    "photo_url": relative(path, "/assets/" + row["photo"]) if ASSET.fullmatch(row.get("photo", "")) else "",
                    **({"collection_names": [row.get("collection", ""), *row.get("additional_collections", "").splitlines()]} if prefix == "products" else {}),
                    **({"map_directions": directions_url(row)} if prefix == "locations" else {}),
                    **({"category_keys": sorted(membership(row))} if prefix == "products" else {}),
                    **({"category_key": category_key(row), "parent_key": category_parent(row)} if prefix == "collections" else {}),
                    **({"price_label": listing_price(row), "availability_text": availability_text(row)} if prefix == "products" else {})}
        public_products = [public_row(row, "products") for row in data["products"]]
        urls = {key: relative(path, target) for key, target in
                {"home": "/", "catalog": "/catalog/", "delivery": "/delivery/", "contact": "/contact/",
                 "checkout": "/checkout/", "about": "/about/", "history": "/customer/account/", "consultation": "/request-a-consultation/"}.items()}
        if preview:
            urls.pop("checkout")
        context = {
            "shop": {**shop, "photo_url": relative(path, "/assets/" + shop["photo"]) if ASSET.fullmatch(shop.get("photo", "")) else "",
                     "logo_url": relative(path, "/assets/" + shop["logo"]) if ASSET.fullmatch(shop.get("logo", "")) else ""},
            "section": section, "preview": preview, "title": title, "description": description,
            "urls": urls, "navigation": [{"url": relative(path, target), "label": label} for target, label in nav],
            "products": public_products,
            "featured_products": featured_products(public_products, shop.get("featured_order", "manual")),
            **{key: [public_row(row, key) for row in data[key]] for key in ("collections", "locations", "areas", "pages")},
            "item": public_row(item, section) if isinstance(item, dict) and section in PREFIXES else item,
            "theme": {"id": design, "version": theme.version,
                      "asset_base": relative(path, "/assets/theme/")},
            "content": storefront_themes.safe_fragment(body),
            "collection_menu": storefront_themes.safe_fragment(collection_tree(path, data["collections"])),
            "navigation_html": storefront_themes.safe_fragment(nav_html),
            "footer_links": storefront_themes.safe_fragment(" ".join(notices)),
            "product_action": storefront_themes.safe_fragment(shop_action(shop, item, preview, data["products"])) if section == "products" else "",
        }
        try:
            if theme.banners:
                preview_key = dict(parse_qsl(query)).get("banner") if preview and section == "home" else None
                context["banner"] = banner_context(theme.banners, shop, path,
                                                   shop_day() if shop_day else date.today(), preview_key)
                context["shop"].pop("banners", None)
            if section == "home":
                hero = context["shop"]["photo_url"] or next(
                    (p["photo_url"] for p in context["featured_products"] if p["photo_url"]), "")
                collection_covers(context["collections"], public_products, hero)
            if bloom:
                context["bloom"] = bloom_settings(context)
                methods = payment_methods(shop)
                context["bloom"].update(
                    local_home=storefront_themes.safe_fragment(local_home(data, path) if section == "home" else ""),
                    year=date.today().year,
                    signup=shop.get("newsletter_mode") != "off",
                    payments=methods,
                    payment_marks=storefront_themes.safe_fragment(
                        payment_marks_template().render(methods=methods, group="footer")),
                    policies=[(label, relative(path, f"/policies/{key}/")) for key, label in POLICIES.items() if shop.get(key)],
                    social=[(name, outside(shop.get(name.lower(), ""))) for name in ("Instagram", "Pinterest", "Facebook")
                            if outside(shop.get(name.lower(), ""))],
                    resources=footer_resources(context, path),
                    subscribe=relative(path, "/website-visitor/newsletter"),
                )
                if section == "catalog":
                    body = (heading("Shop flowers") + catalog_filter(data)
                            + '<details class="bloom-directory"><summary>Browse all collections</summary>'
                            + collection_tree(path, data["collections"]) + '</details>' + products(path, data["products"]))
                    context["content"] = storefront_themes.safe_fragment(body)
            # Checkout stays a core component; themes can style it and change its surrounding layout.
            if section != "checkout":
                custom = theme.render(section, context)
                if custom is not None:
                    # The order form is always supplied by the core, outside the page template.
                    body = (catalog_filter(data) if section == "catalog" else "") + custom
                    if section == "products" and str(context["product_action"]) not in body:
                        body += str(context["product_action"])
            if section == "home" and not bloom:
                body += local_home(data, path)
            context["content"] = storefront_themes.safe_fragment(trail + body + pager(data))
            layout = theme.render("layout", context)
            if layout is not None and str(context["content"]) not in layout:
                raise ValueError("The storefront layout must include the core content.")
        except ValueError:
            return render(original, path, preview=preview, design="garden", builtin_only=True, query=query, demo_bar=demo_bar)
    if layout is None:
        if section == "home" and theme is None:
            body += local_home(data, path)
        layout = f"""<a class="skip" href="#content">Skip to content</a>{preview_note}{announcement}
<header class="top"><div class="top-inner">{link(path, "/", shop["name"], css="brand")}
<nav aria-label="Main navigation">{nav_html}</nav></div></header>
<main id="content">{trail}{body}{pager(data)}</main>
<footer><div><strong>{esc(shop["name"])}</strong> {phone(shop["phone"])} {email(shop["email"])}</div>
<nav aria-label="Policies and social links">{" ".join(notices)}</nav></footer>"""
    else:
        layout = preview_note + announcement + layout
    for hours_label, lines in data.get("_hours", []):
        layout += (f'<details class="flower-hours"><summary>{esc(hours_label)}</summary>'
                   + "".join(f"<div>{esc(line)}</div>" for line in lines) + "</details>")
    tracking = ' data-campaign-tracking="on"' if shop.get("campaign_tracking") and not preview else ""
    theme_style = ""
    if theme:
        css_url = asset_url(path, "theme.css", theme.css())
        if demo_bar:
            css_url += "&theme=" + design
        theme_style = f'<link rel="stylesheet" href="{esc(css_url)}">'
    if demo_bar:
        theme_style += '<link rel="stylesheet" href="/static/live-demo.css">'
        layout = demo_bar + layout
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title><meta name="description" content="{esc(description)}">
<link rel="icon" type="image/png" sizes="64x64" href="{esc(relative(path, FAVICON))}">
<link rel="apple-touch-icon" sizes="192x192" href="{esc(relative(path, TOUCH_ICON))}">
{'<meta name="robots" content="noindex, nofollow">' if not indexable else ''}
{verify_tag}{canonical}{social}<link rel="stylesheet" href="{esc(asset_url(path, "site.css", core_css()))}">{theme_style}{data_markup}{scripts}</head>
<body data-storefront-design="{esc(design)}"{tracking}>{layout}</body></html>""", "text/html"


