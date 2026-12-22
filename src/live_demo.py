"""Run the normal POS against a disposable, freshly published sample shop."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from functools import cache
import hashlib
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from threading import Event

from app import demo, demo_customers, order_notifications, storefront
from . import demo_catalog, demo_history
from .init_clean import initialize

ROOT = Path(__file__).resolve().parents[1]
HOUR = 3600


def create_shop(directory):
    """Exclusively create a database. Never restore over an existing installation."""
    path = initialize(Path(directory) / "pos.sqlite", demo=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        db.executemany("INSERT OR REPLACE INTO meta(k,v) VALUES (?,?)", [
            ("live_demo", "1"), ("live_demo_id", os.urandom(16).hex()),
            ("operator_storefront_hosting", "1"), ("operator_storefront_design", storefront.demo_themes()[0][0])])
        street, locality = demo_customers.SHOP_STREET, demo_customers.SHOP_LOCALITY
        db.executemany("UPDATE settings SET value=? WHERE key=?",
                       [("Bellflower", "shop_name"), (street, "shop_addr1"), (locality, "shop_addr2")])
        db.execute("""UPDATE locations SET settings=json_set(settings,'$.shop_addr1',?,'$.shop_addr2',?)
                      WHERE id IN (1,2)""", (street, locality))
        db.execute("""INSERT OR REPLACE INTO settings(key,value,label,kind)
                      VALUES ('delivery_default','8.00','Local delivery','money')""")
        db.execute("UPDATE locations SET name='Bellflower' WHERE id=1")
        db.execute("UPDATE locations SET settings=json_set(settings,'$.storefront_selectable',0) WHERE id=2")

        @cache
        def photo(asset):
            data = (ROOT / asset).read_bytes()
            name = hashlib.sha256(data).hexdigest()[:32] + ".webp"
            db.execute("INSERT INTO storefront_photos VALUES (?, 'image/webp', ?, ?)", (name, data, now))
            storefront.remember_image_size(db, name, data)
            return name

        shop = dict(name="Bellflower", phone="803-555-0140", email="flowers@bellflower.example",
                    website_url=storefront.hosted_origin() or "https://bellflower.example",
                    headline="Bellflower | Flowers in Orangeburg", intro="Handmade bouquets for delivery and pickup in Orangeburg.",
                    photo=photo("app/static/login-themes/spring.webp"), photo_alt="Spring flowers at the Bellflower counter",
                    about=("At nine each morning we roll our buckets of fresh flowers out to the sidewalk on Carolina Avenue. "
                           "Stop by for a single stem, or tell us a little about the person you have in mind.\n\n"
                           "A favorite color, a kitchen full of yellow pottery, a memory of sweet peas in a grandmother’s "
                           "garden. Those are the details that help us choose the flowers. We arrange each order here "
                           "in Orangeburg, tuck in your card and deliver it ourselves."),
                    gallery=[dict(photo=photo("app/static/login-themes/spring.webp"), caption="Inside our Carolina Avenue shop")],
                    delivery=("Delivery within 25 miles is $8. Pickup is free. Choose a date at checkout. "
                              "Our drivers deliver Monday through Saturday during shop hours.\n\n"
                              "For offices, include the company name and suite. For a service, share the family name, "
                              "venue and start time so we can arrange delivery before guests arrive."),
                    substitutions=("We choose blooms as the seasons change. If a stem is unavailable, we match the color, "
                                   "shape and value of the arrangement. Tell us in the order notes if a flower is essential."),
                    returns=("If an arrangement arrives damaged, call the shop on the day it arrives. Keep the flowers "
                             "and your order number handy so we can talk through a replacement."),
                    privacy="This shared demonstration resets hourly. Please use fictional information only.",
                    newsletter_mode="off")
        location = dict(name="Bellflower", address=street, city=demo_customers.SHOP_CITY, region="SC",
                        zip=demo_customers.SHOP_ZIP,
                        phone=shop["phone"], hours="Monday to Saturday, 9 am to 5 pm",
                        description="Pick up orders at our flower counter on Carolina Avenue.",
                        photo=shop["photo"], photo_alt=shop["photo_alt"], map_mode="off", delivery_slug="orangeburg")
        areas = [
            dict(name="Orangeburg", region="SC", collection_id="arrangements",
                 description="We deliver to homes and workplaces within 25 miles of our Orangeburg shop.",
                 questions="Can I pick up instead? | Choose pickup at checkout. We’ll have your flowers ready at the counter.\n"
                           "How much is delivery? | Each local delivery costs $8."),
            dict(name="Willow Hall Chapel", kind="facility", collection_id="sympathy-and-funeral",
                 description="For a visitation or funeral, include the service time and family name in the delivery notes."),
        ]
        pages = [
            dict(title="Weddings & events", slug="weddings", photo=photo("src/demo-photos/weddings.webp"),
                 photo_alt="Peach and ivory garden roses on an outdoor wedding table",
                 description="From a hand-tied bouquet for two to a long table under the oaks, we design wedding flowers "
                             "around your venue, season and budget.\n\n"
                             "For a first conversation, bring your date, a guest count and a few colors you love. "
                             "We’ll plan the personal flowers, ceremony pieces and reception tables together.",
                 local_links="Contact the shop | /contact/\nBrowse seasonal flowers | /collections/seasonal-favorites/"),
            dict(title="Flower care", slug="flower-care", photo=photo("src/demo-photos/bright-5.webp"),
                 photo_alt="Pink tulips in a clear vase",
                 description="Start with a clean vase and cool water. Trim a half inch off the stems at an angle and "
                             "remove any leaves below the waterline.\n\nTop up the vase each morning. Every other day, "
                             "rinse it out, replace the water and give the stems a fresh cut. A spot away from direct "
                             "sun, heating vents and ripening fruit will keep the flowers looking their best.",
                 local_links="Shop arrangements | /collections/arrangements/"),
            dict(title="Common questions", slug="faq", photo=photo("src/demo-photos/florist2-5.webp"),
                 photo_alt="A hand-tied seasonal bouquet ready for pickup",
                 description="What does Designer’s Choice mean?\nChoose a palette and price. Our florist will select the "
                             "best stems at the counter that morning.\n\nWhich size is pictured?\nStandard is the size "
                             "shown. Deluxe adds extra stems and Premium adds more focal flowers.\n\n"
                             "Can I include a gift?\nChoose chocolates, balloons or a teddy bear with your bouquet. "
                             "Write a personal card message at checkout.",
                 local_links="Designer’s Choice | /collections/designers-choice/\nDelivery and pickup | /delivery/"),
        ]
        draft = storefront.normalize(db, dict(shop=shop, locations=[location], areas=areas, pages=pages,
                                              **demo_catalog.populate(db, photo)))
        published = storefront.snapshot(db, draft, publish=True)
        storefront.record_page_changes(db, published, None, now)
        db.execute("INSERT INTO storefront VALUES (1,1,?,?,?)",
                   (storefront.serialized(draft), storefront.serialized(published), now))
        storefront.set_activation(db, True)
        # Both inboxes and both sales screens use the same shop-wide preferences.
        for key, value in {order_notifications.ALERT_SOUND_SETTING: "youve-got-order",
                           **dict.fromkeys(order_notifications.TOGGLES, "1")}.items():
            _, label, kind = order_notifications.SETTINGS[key]
            db.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES (?,?,?,?)",
                       (key, value, label, kind))
        demo.seed_roles(db)
        demo_history.seed(db, published)
    return path


def worker_environment(directory):
    # Never inherit a customer database path, payment credentials, SMTP settings or session keys.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "TZ", "POS_STOREFRONT_ORIGIN") if k in os.environ}
    env.update(POS_DEMO="live", HOME=str(directory), TMPDIR=str(directory))
    for key, name in (("DB", "pos.sqlite"), ("SECRET", "session.key"), ("HASH", "owner.hash"),
                      ("INITIAL_PASSWORD_FILE", "initial-password"), ("SMTP_PASSWORD_FILE", "smtp-password"),
                      ("GOOGLE_KEYS_DIR", "google-keys"), ("PRINTS", "print-archive"), ("GALLERIES", "galleries")):
        env["POS_" + key] = str(directory / name)
    return env


def supervise(args, stop, *, interval=HOUR):
    """Give each generation its own process, files, caches and session key."""
    # Keep a single worker and prevent a second env file from overriding isolation.
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--proxy-headers", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--forwarded-allow-ips", default="127.0.0.1")
    options = parser.parse_args(args)
    command = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", options.host,
               "--port", str(options.port), "--timeout-graceful-shutdown", "3",
               "--proxy-headers" if options.proxy_headers else "--no-proxy-headers",
               "--forwarded-allow-ips", options.forwarded_allow_ips]
    while not stop.is_set():
        with TemporaryDirectory(prefix="flower-shop-live-demo-") as temp:
            directory = Path(temp)
            create_shop(directory)
            if stop.is_set():
                return
            child = subprocess.Popen(command, cwd=ROOT, env=worker_environment(directory))
            try:
                deadline = time.monotonic() + interval
                while not stop.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if child.poll() is not None:
                        raise SystemExit(child.returncode or 1)
                    stop.wait(min(remaining, 1))
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()


if __name__ == "__main__":
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    supervise(sys.argv[1:], stop)
