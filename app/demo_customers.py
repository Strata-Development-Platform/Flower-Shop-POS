"""Immutable demo contacts and public delivery sites. No live address or routing lookups."""
from dataclasses import dataclass
from functools import cache, lru_cache
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from random import Random

SHOP_STREET = "1692 Carolina Ave"
SHOP_CITY = "Orangeburg"
SHOP_ZIP = "29115"
SHOP_LOCALITY = f"{SHOP_CITY}, SC {SHOP_ZIP}"
SHOP_LAT, SHOP_LON = 33.502351, -80.865769
CUSTOMER_COUNT = 180
FIRST = """Amelia Malcolm Sofia Evelyn Marcus Charlotte Isaac Olivia Jordan Mia Avery Naomi
           Andre Eleanor Noah Xavier Tasha Leo Grace Harper Nina Thomas Maya Gabriel Lisa Ava
           Dev Erica Alexander Elijah Priya Hannah Simone Vivian Jason Iris Mateo Evelyn Claire
           Elijah Madison Phillip Taylor Emma Luis Camden Jordan Kendall Douglas Joy Aisha Celia
           Danielle Patrick Diana Kyla Lauren Tyler Clara Leah Luis Henry Isaac Sadie James""".split()
LAST = """Murray Navarro Bryant Graves Spencer Brooks Flores Nguyen Price Taylor Moore Hall
          Rivera Carter Sanchez Sims Watson Kim Dawson Ellis Jenkins Lewis Gallagher Patel Chen
          Henderson Ortiz Richardson Brown Murphy Dawson Stanley Reed Hall Torres Scott Walker
          Cooper Stone Lin Mason Bailey Edwards Davis Wallace Mitchell Washington Ramos Adams""".split()


@dataclass(frozen=True)
class Address:
    street: str
    city: str
    postal: str
    latitude: float
    longitude: float
    outbound: float
    inbound: float

    @property
    def raw(self):
        return f"{self.street}\n{self.city}, SC {self.postal}"

    @property
    def round_trip(self):
        return round(self.outbound + self.inbound, 1)

    def within_range(self):
        lat1, lat2 = radians(SHOP_LAT), radians(self.latitude)
        hav = (sin((lat2 - lat1) / 2) ** 2
               + cos(lat1) * cos(lat2) * sin(radians(self.longitude - SHOP_LON) / 2) ** 2)
        distance = 2 * 3958.8 * asin(sqrt(hav))
        return 0 < distance <= 25 and 0 < self.outbound <= 25 and 0 < self.inbound <= 25


@cache
def destinations():
    places = {}
    for line in Path(__file__).with_name("demo-addresses.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        street, city, postal, lat, lon, outbound, inbound, _source = line.split("|")
        place = Address(street, city, postal, float(lat), float(lon), float(outbound), float(inbound))
        if not place.within_range() or place.raw in places:
            raise ValueError(f"Invalid or repeated demo destination {place.raw}")
        places[place.raw] = place
    return places


@lru_cache(maxsize=1)
def addresses(generation):
    """One distinct, repeatable address per customer for this hourly shop."""
    return tuple(Random(generation).sample(list(destinations().values()), CUSTOMER_COUNT))


@cache
def names():
    pairs = sorted({(first, last) for first in FIRST for last in LAST})
    return tuple(Random(42).sample(pairs, CUSTOMER_COUNT - 4))


def contact(generation, cid):
    """Reconstruct only the original sample data, even after a visitor edits the POS."""
    if type(cid) is not int or not 5 <= cid <= CUSTOMER_COUNT:
        raise ValueError("Reload the demo checkout.")
    n = cid - 5
    first, last = names()[n]
    phone = f"{803 if n < 90 else 839}-555-{105 + n % 90:04d}"
    return (f"{first} {last}", f"{first}.{last}@example.invalid".lower(), phone, addresses(generation)[cid - 1])


def order_fields(db, email, billing, shipping):
    """Match accepted demo orders to the same account and route as the sample inbox."""
    buyer = db.execute("SELECT customer_id FROM customers WHERE email=? AND billing_raw=? AND customer_id BETWEEN 1 AND ?",
                       (email, billing, CUSTOMER_COUNT)).fetchone()
    place = destinations().get(shipping)
    return {"customer_id": buyer[0] if buyer else None, "estimated_round_trip_miles": place.round_trip if place else None}
