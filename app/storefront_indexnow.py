"""Optional change notifications for a single verified storefront."""
from contextlib import closing
from http.client import HTTPSConnection
import json
import os
import re
from urllib.parse import urlsplit

if __package__:
    from . import storefront_pages as pages
else:
    import storefront_pages as pages


def verification_key(pos):
    if getattr(pos, "DEMO_MODE", False) or getattr(pos, "LIVE_DEMO", False):
        return ""
    key = os.getenv("POS_STOREFRONT_INDEXNOW_KEY", "")
    return key if re.fullmatch(r"[a-zA-Z0-9-]{8,128}", key) else ""


def page_versions(storefront, data):
    """Compare saved public content only. Ignore random ordering, visits and timestamps."""
    if not data:
        return {}
    storefront.filter_unavailable(data)
    shop = data["shop"]
    versions = dict(storefront.page_fingerprints(data))
    # Listing changes also affect the containing categories, including their parents.
    categories = {pages.category_key(row): [] for row in data["collections"]}
    membership = pages.category_memberships(data["collections"])
    cards = []
    for product in data["products"]:
        card = tuple(product.get(key) for key in ("slug", "title", "photo", "photo_alt", "price_cents",
                                                  "sizes", "availability"))
        cards.append(card)
        for key in membership(product):
            if key in categories:
                categories[key].append(card)
    local = pages.shop_locality(data)
    links = [(path, (row.get("title") or row.get("name")) if isinstance(row, dict) else None)
             for path, (_, row) in pages.routes(data).items() if path not in pages.PRIVATE_PAGES]
    featured = [(card, row.get("featured_position"), row.get("featured_sequence"))
                for card, row in zip(cards, data["products"]) if row.get("featured")]
    home = {k: v for k, v in shop.items() if not k.startswith("review_") and k != "campaign_tracking"}
    versions["/"] = (home, data["locations"], data["collections"], featured or cards[:6])
    versions["/catalog/"] = (shop["name"], local, data["collections"], cards)
    versions["/delivery/"] = (shop["name"], shop["delivery"], data["areas"], local)
    versions["/contact/"] = (shop["name"], shop["phone"], shop["email"], data["locations"], shop.get("contact_form"))
    versions["/sitemap/"] = links
    if shop["about"]:
        versions["/about/"] = (shop["name"], shop["about"], shop.get("about_html"), shop.get("gallery"))
    if shop.get("consultations"):
        versions["/request-a-consultation/"] = (shop["name"], local)
    for group in data["collections"]:
        versions[pages.url_for("collections", group)] = (
            shop["name"], local, group, categories[pages.category_key(group)])
    return versions


def submit(origin, key, paths):
    # Do not accept a destination or follow redirects from the network.
    body = json.dumps({"host": urlsplit(origin).hostname, "key": key,
                       "urlList": [origin + path for path in paths]}).encode("utf-8")
    with closing(HTTPSConnection("api.indexnow.org", timeout=5)) as connection:
        connection.request("POST", "/indexnow", body, {"Content-Type": "application/json; charset=utf-8"})
        return connection.getresponse().status


def notify(pos, previous, published):
    """Best effort, after commit and outside the publish response and database lock."""
    try:
        storefront = pos.storefront
        origin = storefront.hosted_origin()
        key = verification_key(pos)
        if not key or not origin:
            return
        old = json.loads(previous) if previous else None
        current = json.loads(published)
        if any(snapshot["shop"]["website_url"] != origin for snapshot in (old, current) if snapshot):
            return
        before = page_versions(storefront, old)
        after = page_versions(storefront, current)
        paths = sorted(path for path in before.keys() | after.keys()
                       if path not in pages.PRIVATE_PAGES and before.get(path) != after.get(path))
        if not paths:
            return
        with closing(pos.get_db()) as db:
            row = db.execute("SELECT published FROM storefront WHERE id=1").fetchone()
            if not row or row["published"] != published or not storefront.live_enabled(db):
                return
        status = submit(origin, key, paths)
        if status not in (200, 202):
            pos.LOGGER.warning("IndexNow returned HTTP %s for %s public paths. Check verification.", status, len(paths))
        else:
            pos.LOGGER.info("IndexNow received %s public paths (HTTP %s).", len(paths), status)
    except Exception as exc:
        # A notification failure cannot undo a publication. Never log the key, URL list or response.
        pos.LOGGER.warning("IndexNow notification failed (%s). Check the public sitemap.", type(exc).__name__)
