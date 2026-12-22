"""Project purchases under a stable buyer account without rewriting archived orders."""

from collections import defaultdict
from copy import copy
from difflib import SequenceMatcher
from hashlib import sha256
import json
import re
import sqlite3


MATCH_FIELDS = ('name', 'email', 'phone', 'street', 'city', 'state', 'zip', 'country', 'company')


def possible_matches(accounts, profile):
    """Suggest registered accounts without merging people or loading their ledger."""
    def words(value):
        return ' '.join(re.findall(r'[^\W_]+', str(value or '').casefold()))

    def phone(value):
        digits = re.sub(r'\D', '', str(value or ''))
        return digits[-10:] if len(digits) >= 7 else ''

    name, number = words(profile.get('name')), phone(profile.get('phone'))
    email = financials.buyer_email(profile.get('email'))
    street, postal = words(profile.get('street')), words(profile.get('zip'))
    matches = []
    for key, primary in accounts.profiles.items():
        if primary.get('customer_id') is None:
            continue
        reasons = set()
        score = 0
        for contact in accounts.members.get(key, [primary]):
            other = words(contact.get('name'))
            if email and email == financials.buyer_email(contact.get('email')):
                reasons.add('Same email'); score = max(score, 100)
            if number and number in {phone(contact.get(field)) for field in ('phone', 'phone_home', 'phone_cell')}:
                reasons.add('Same phone'); score = max(score, 100)
            if len(name) >= 3 and name == other:
                reasons.add('Same name'); score = max(score, 95)
            elif min(len(name), len(other)) >= 5 and (SequenceMatcher(None, name, other).ratio() >= .86
                    or len(name.split()) >= 2 and set(name.split()) == set(other.split())):
                reasons.add('Similar name'); score = max(score, 75)
            if len(street) >= 5 and street == words(contact.get('street')) and (not postal or not contact.get('zip') or postal == words(contact.get('zip'))):
                reasons.add('Same address'); score = max(score, 60)
        if reasons:
            primary = customer_updates.mailing_fields(primary)
            matches.append((score, {**{field: primary.get(field) for field in ('customer_id', *MATCH_FIELDS)},
                                    'account_key': key, 'match_reasons': sorted(reasons),
                                    'billing_address': customer_updates.mailing_address(primary, include_attention=False),
                                    'billing_custom': bool(primary.get('billing_custom'))}))
    matches.sort(key=lambda pair: (-pair[0], words(pair[1]['name']), pair[1]['customer_id']))
    rows = [row for _, row in matches[:10]]
    # Bind the explicit "create new" decision to these sender details and all matches,
    # so a changed contact or a new matching account requires another review.
    material = [{field: profile.get(field) or '' for field in MATCH_FIELDS},
                [(row['customer_id'], row['match_reasons']) for _, row in matches]]
    return {'rows': rows, 'total': len(matches),
            'review_token': sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()}

if __package__:
    from . import financials, imported_payments, customer_updates
else:
    import financials
    import imported_payments
    import customer_updates


def links(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_account_links'").fetchone():
        return {}
    return dict(db.execute("SELECT customer_id,primary_customer_id FROM customer_account_links"))


def merge(db, primary_id, duplicate_id):
    primary = db.execute("SELECT 1 FROM customers WHERE customer_id=?", (primary_id,)).fetchone()
    duplicate = db.execute("SELECT 1 FROM customers WHERE customer_id=?", (duplicate_id,)).fetchone()
    if not primary or not duplicate:
        raise LookupError("Choose two existing customer profiles.")
    aliases = links(db)
    primary_id = aliases.get(primary_id, primary_id)
    duplicate_id = aliases.get(duplicate_id, duplicate_id)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cardpointe_test_accounts'").fetchone():
        test_ids = {row[0] for row in db.execute('SELECT customer_id FROM cardpointe_test_accounts')}
        if any(aliases.get(cid,cid) in (primary_id,duplicate_id) for cid in test_ids):
            raise ValueError('Sandbox test accounts cannot be merged with other customer accounts.')
    if primary_id == duplicate_id:
        return primary_id, None
    db.execute("""CREATE TABLE IF NOT EXISTS customer_account_links (
        customer_id INTEGER PRIMARY KEY REFERENCES customers(customer_id),
        primary_customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
        CHECK (customer_id != primary_customer_id)
    )""")
    db.execute("UPDATE customer_account_links SET primary_customer_id=? WHERE primary_customer_id=?",
               (primary_id, duplicate_id))
    db.execute("INSERT INTO customer_account_links(customer_id,primary_customer_id) VALUES (?,?)",
               (duplicate_id, primary_id))
    return primary_id, duplicate_id


def account_key(customer_id):
    return f"customer:{customer_id}"


def add_order_account_links(db, rows):
    """Resolve the actual buyer account, including merged profiles and linked guest orders."""
    if not rows:
        return
    ids = json.dumps([row["entity_id"] for row in rows])
    orders = [dict(row) for row in db.execute(
        "SELECT entity_id, customer_id, customer_name, customer_email, guest_email_key "
        "FROM orders WHERE entity_id IN (SELECT value FROM json_each(?))", (ids,))]
    # For registered buyers the order list only needs the primary name. Guest
    # email resolution still needs the complete contact and alias history.
    assigned = order_links(db)
    aliases = links(db)
    buyers = {order["entity_id"]: assigned.get(order["entity_id"], order["customer_id"]) for order in orders}
    primary = {eid: aliases.get(cid, cid) for eid, cid in buyers.items()}
    names = dict(db.execute("SELECT customer_id, name FROM customers WHERE customer_id IN "
                            "(SELECT value FROM json_each(?))", (json.dumps(list(primary.values())),)))
    if all(primary[order["entity_id"]] in names or
           not (order["guest_email_key"] or order["customer_email"]) for order in orders):
        for row in rows:
            cid = primary.get(row["entity_id"])
            row["customer_account_key"] = account_key(cid) if cid in names else None
            row["customer_account_name"] = names.get(cid)
        return
    accounts = Accounts(db, order_rows=orders, lookup_only=True)
    for row in rows:
        key = accounts.order_accounts.get(row["entity_id"])
        row["customer_account_key"] = key
        row["customer_account_name"] = accounts.profiles.get(key, {}).get("name") if key else None


MISSING_BUYER_FIELD = "imported_missing_buyer"


def order_links(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_order_links'").fetchone():
        return {}
    return dict(db.execute("SELECT entity_id,customer_id FROM customer_order_links"))


def link_order(db, entity_id, customer_id):
    order = db.execute("SELECT customer_id FROM orders WHERE entity_id=?", (entity_id,)).fetchone()
    if order is None or not db.execute("SELECT 1 FROM customers WHERE customer_id=?", (customer_id,)).fetchone():
        raise LookupError("Order or customer profile not found.")
    if db.execute("SELECT 1 FROM customers WHERE customer_id=?", (order["customer_id"],)).fetchone():
        raise ValueError("This order already belongs to a registered customer. Link duplicate profiles from Customer Accounts.")
    primary = links(db).get(customer_id, customer_id)
    db.execute("""CREATE TABLE IF NOT EXISTS customer_order_links (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        customer_id INTEGER NOT NULL REFERENCES customers(customer_id)
    )""")
    previous = db.execute("SELECT customer_id FROM customer_order_links WHERE entity_id=?", (entity_id,)).fetchone()
    db.execute("INSERT INTO customer_order_links(entity_id,customer_id) VALUES (?,?) "
               "ON CONFLICT(entity_id) DO UPDATE SET customer_id=excluded.customer_id", (entity_id, primary))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='late_fee_assessments'").fetchone():
        for fee in db.execute('SELECT fee_entity_id FROM late_fee_assessments WHERE parent_entity_id=?', (entity_id,)).fetchall():
            db.execute("""INSERT INTO customer_order_links(entity_id,customer_id) VALUES (?,?)
                ON CONFLICT(entity_id) DO UPDATE SET customer_id=excluded.customer_id""", (fee[0], primary))
    return primary, previous["customer_id"] if previous else None


def matching_profiles(db, orders, aliases):
    """Only materialize buyers that can contribute to these orders' account keys."""
    ids = {row["customer_id"] for row in orders}
    ids.update(order_links(db).values())
    ids.update(aliases)
    ids.update(aliases.values())
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='customer_contact_versions'").fetchone():
        ids.update(row[0] for row in db.execute("SELECT DISTINCT customer_id FROM customer_contact_versions"))
    # Match the same Unicode case folding as buyer_email, including shared addresses.
    emails = {financials.buyer_email(row["guest_email_key"]) or financials.buyer_email(row["customer_email"])
              for row in orders}
    emails.discard(None)
    if emails:
        ids.update(cid for cid, email in db.execute("SELECT customer_id,email FROM customers")
                   if str(email or "").strip().casefold() in emails)
    return db.execute("SELECT * FROM customers WHERE customer_id IN (SELECT value FROM json_each(?))",
                      (json.dumps(list(ids)),))


class Accounts:
    def __init__(self, db, ledger=None, *, order_rows=None, lookup_only=False):
        self.db = db
        self.aliases = links(db)
        customers = (matching_profiles(db, ledger.raw_orders if ledger is not None else order_rows, self.aliases)
                     if lookup_only else db.execute("SELECT * FROM customers"))
        profiles = {row["customer_id"]: dict(row) for row in customers}
        self.profiles = {}
        self.members = defaultdict(list)
        self.orders = defaultdict(list)
        self.order_accounts = {}
        self._search_rows = None
        self._search_text = {}
        self._search_phones = {}
        resolve_guests = ledger is not None or order_rows is not None
        emails = defaultdict(set)
        for cid, customer in profiles.items():
            primary = self.aliases.get(cid, cid)
            if primary not in profiles:
                primary = cid
            key = account_key(primary)
            self.profiles[key] = profiles[primary]
            self.members[key].append(customer)
            if resolve_guests and (email := financials.buyer_email(customer["email"])):
                emails[email].add(key)
        # Retain earlier contact values when an administrator chooses a different
        # primary value during a merge. They remain searchable and keep guest
        # history associated with its original account.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='customer_contact_versions'").fetchone():
            for row in db.execute('SELECT customer_id,profile FROM customer_contact_versions ORDER BY id'):
                cid = row['customer_id']
                primary = self.aliases.get(cid, cid)
                if primary not in profiles:
                    continue
                contact = json.loads(row['profile'])
                key = account_key(primary)
                if any(all(member.get(field) == contact.get(field) for field in ('name','email','phone','phone_home','phone_cell','street','city','state','zip','company','billing_raw','shipping_raw')) for member in self.members[key]):
                    continue
                self.members[key].append(contact)
                if resolve_guests and (email := financials.buyer_email(contact.get('email'))):
                    emails[email].add(key)
        if ledger is not None:
            order_rows = reversed(ledger.raw_orders)
        if order_rows is None:
            return
        assigned = order_links(db)
        unlinked = {row[0] for row in db.execute(
            "SELECT row_id FROM audit_log WHERE tbl='orders' AND actor='import' AND field=?",
            (MISSING_BUYER_FIELD,),
        )}
        for order in order_rows:
            eid, cid = order["entity_id"], order["customer_id"]
            cid = assigned.get(eid, cid)
            key = None
            email = financials.buyer_email(order["guest_email_key"]) or financials.buyer_email(order["customer_email"])
            if cid in profiles:
                key = account_key(self.aliases.get(cid, cid))
            elif email and str(eid) not in unlinked:
                matches = emails[email]
                if len(matches) == 1:
                    key = next(iter(matches))
                else:
                    key = "guest:" + sha256(email.encode()).hexdigest()[:24]
                    self.profiles.setdefault(key, {
                        "customer_id": None, "name": "Guest orders for shared email" if matches else
                        (order["customer_name"] or "Guest buyer"), "email": email,
                        "phone": None, "city": None, "state": None,
                        "ambiguous_email": len(matches) > 1,
                    })
            if key:
                self.order_accounts[eid] = key
                if ledger is not None:
                    self.orders[key].append(ledger.entries[eid])
                    if eid in ledger.reversals:
                        self.orders[key].append(ledger.reversals[eid])

    def with_ledger(self, ledger):
        accounts = copy(self)
        accounts.orders = defaultdict(list)
        for order in reversed(ledger.raw_orders):
            eid = order["entity_id"]
            if key := self.order_accounts.get(eid):
                accounts.orders[key].append(ledger.entries[eid])
                if eid in ledger.reversals:
                    accounts.orders[key].append(ledger.reversals[eid])
        return accounts

    def search(self, term, *, registered_only=False, limit=None):
        term = term.casefold().strip()
        phone = re.sub(r"\D", "", term) if re.fullmatch(r"[+0-9(). -]+", term) else ""
        if self._search_rows is None:
            self._search_rows = sorted(self.profiles.items(), key=lambda pair: ((pair[1]["name"] or "").casefold(), pair[0]))
        matched = []
        for key, profile in self._search_rows:
            if registered_only and profile["customer_id"] is None:
                continue
            if term and not self._matches_contact(key, profile, term, phone):
                continue
            matched.append((key, profile))
            if len(matched) == limit:
                break
        return matched

    def _matches_contact(self, key, profile, term, phone):
        # Browsing an unfiltered list needs no normalization. Autocomplete
        # stops at ten results, and only phone searches need digit strings.
        if key not in self._search_text:
            fields = ("name", "company", "attention", "email", "phone", "phone_home", "phone_cell")
            contacts = self.members.get(key) or [profile]
            self._search_text[key] = tuple(str(c[f]).casefold() for c in contacts for f in fields if c.get(f))
        if any(term in value for value in self._search_text[key]):
            return True
        if len(phone) < 3:
            return False
        if key not in self._search_phones:
            contacts = self.members.get(key) or [profile]
            self._search_phones[key] = tuple(re.sub(r"\D", "", str(c[f])) for c in contacts
                                             for f in ("phone", "phone_home", "phone_cell") if c.get(f))
        return any(phone in value for value in self._search_phones[key])

    def list_row(self, key, profile):
        entries = self.orders[key]
        totals = financials.summarize(entries)
        dates = [row["business_date"] for row in entries if row["business_date"] and row["included"] and row["kind"] == "Invoice"]
        return financials.public_money({
            **{field: profile.get(field) for field in ("customer_id", "name", "email", "phone", "phone_home", "phone_cell", "city", "state", "street", "zip")},
            "account_key": key, "order_count": totals["invoices"], "lifetime_value": totals["net_invoiced"] / 100,
            "last_order_at": max(dates, default=None),
            "linked_profiles": len({member["customer_id"] for member in self.members.get(key, [])}), **totals,
        })

    def commonly_ordered(self, key, ledger):
        catalog = list(self.db.execute("SELECT fn_id,sku,name,price,category FROM catalog"))
        by_sku = {row["sku"]: row for row in catalog if row["sku"]}
        by_product = defaultdict(list)
        for row in catalog:
            if row["fn_id"]:
                by_product[row["fn_id"]].append(row)
        counts = defaultdict(set)
        suggestions = {}
        fee_ids = {row[0] for row in self.db.execute("SELECT fee_entity_id FROM late_fee_assessments")} if self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='late_fee_assessments'").fetchone() else set()
        orders = sorted(self.orders[key], key=lambda order: (order["business_date"] or "", order["entity_id"]), reverse=True)
        for order in orders:
            if not order["included"] or order["kind"] != "Invoice" or order["entity_id"] in fee_ids or order.get("order_type") == "House Account / Late Fee":
                continue
            eid = order["entity_id"]
            for item in ledger.lines[eid]:
                name = " ".join((item["name"] or "").split())
                if not name or item["voided"] or not item["qty"] or item["qty"] < 0:
                    continue
                variant = " ".join((item["variant"] or "").split())
                catalog_item = by_sku.get(item["sku"])
                products = by_product.get(item["product_id"], ())
                if catalog_item is None and len(products) == 1:
                    catalog_item = products[0]
                if catalog_item is not None:
                    identity = ("catalog", catalog_item["sku"] or catalog_item["fn_id"], variant.casefold())
                    price = financials.cents(catalog_item["price"])
                    sku, product_id, category = (catalog_item[field] for field in ("sku", "fn_id", "category"))
                    name = catalog_item["name"] or name
                else:
                    identity = ("custom", item["sku"] or item["product_id"] or name.casefold(), variant.casefold())
                    price = None
                    sku, product_id, category = item["sku"], item["product_id"], item["category"]
                source = "Catalog price" if price is not None and price >= 0 else "Last ordered price"
                if source == "Last ordered price":
                    price = financials.cents(item["price"])
                counts[identity].add(eid)
                suggestions.setdefault(identity, {"name": name, "variant": variant, "sku": sku, "product_id": product_id,
                    "category": category, "price": price / 100 if price is not None and price >= 0 else None,
                    "price_source": source if price is not None and price >= 0 else None})
        ranked = sorted((identity for identity in suggestions if len(counts[identity]) >= 2),
                        key=lambda identity: -len(counts[identity]))
        return [{**suggestions[identity], "order_count": len(counts[identity])} for identity in ranked[:12]]

    def detail(self, key, params):
        if key not in self.profiles:
            return None
        profile = self.profiles[key]
        entries = sorted(self.orders[key], key=lambda row: (row["business_date"] or "", row["entity_id"]), reverse=True)
        stats = self.list_row(key, profile)
        history = financials.page_rows([financials.ledger_record(row) for row in entries], params)
        collections = []
        collection_ids = [row["entity_id"] for row in entries if row["kind"] != "Cancelled"]
        if collection_ids and self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoice_collections'").fetchone():
            selected = (json.dumps(collection_ids),)
            collections.extend(financials.public_money(dict(row)) for row in self.db.execute(
                """SELECT c.id,c.entity_id,c.location_id,c.collected_at,c.method,c.check_number,c.cents AS paid,o.increment_id,
                          coalesce(o.selling_location_id,1) AS selling_location_id
                   FROM invoice_collections c JOIN orders o USING(entity_id)
                   WHERE c.entity_id IN (SELECT value FROM json_each(?))""", selected))
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='invoice_adjustments'").fetchone():
                collections.extend(financials.public_money(dict(row)) for row in self.db.execute(
                    """SELECT a.id,a.entity_id,a.location_id,a.posted_at AS collected_at,a.kind AS method,
                       -a.cents AS paid,o.increment_id,coalesce(o.selling_location_id,1) AS selling_location_id
                       FROM invoice_adjustments a JOIN orders o USING(entity_id)
                       WHERE a.entity_id IN (SELECT value FROM json_each(?))""", selected))
            collections.sort(key=lambda row: (row["collected_at"], row["id"]), reverse=True)
        if __package__:
            from . import store_credit
        else:
            import store_credit
        credits = store_credit.history(self.db, profile.get("customer_id"))
        return {
            **stats,
            "store_credit_balance": sum(row["cents"] for row in credits) / 100,
            "store_credit_history": [{**row, "amount":row["cents"] / 100} for row in credits],
            "company": profile.get("company"), "billing_raw": profile.get("billing_raw"),
            "mailing_address": customer_updates.mailing_address(profile),
            "shipping_raw": profile.get("shipping_raw"), "fax": profile.get("fax"),
            "since": profile.get("since"), "ambiguous_email": profile.get("ambiguous_email", False),
            "members": [{field: member.get(field) for field in ("customer_id", "name", "email", "phone", "phone_home", "phone_cell", "company", "street", "city", "state", "zip", "billing_raw", "shipping_raw")}
                        for member in self.members.get(key, [])],
            "history": history,
            "collections": financials.page_rows(collections, params),
            "imported_activity": imported_payments.account_events(self.db, [row["entity_id"] for row in history["rows"]]),
        }
