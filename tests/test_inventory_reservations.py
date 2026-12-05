import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from app import inventory_reservations as inventory


class InventoryReservationsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT)")
        self.db.executemany("INSERT INTO catalog VALUES(?,?,?)", [("ROSE", 3, "in-stock"), ("CUSTOM", None, "untracked")])
        inventory.migrate(self.db)
        self.db.commit()

    def test_holds_limit_competing_orders_and_consume_once(self):
        self.db.execute("BEGIN IMMEDIATE")
        self.assertEqual(inventory.reserve(self.db, "order-a", {"ROSE": 2, "CUSTOM": 1}), "reserved")
        self.assertEqual(inventory.reserve(self.db, "order-a", {"ROSE": 2, "CUSTOM": 1}), "reserved")
        with self.assertRaisesRegex(ValueError, "different order"):
            inventory.reserve(self.db, "order-a", {"ROSE": 1})
        with self.assertRaisesRegex(ValueError, "Not enough"):
            inventory.reserve(self.db, "order-b", {"ROSE": 2})
        self.assertEqual(inventory.settle(self.db, "order-a", "consume"), "consumed")
        self.assertEqual(inventory.settle(self.db, "order-a", "consume"), "consumed")
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], 1)
        with self.assertRaisesRegex(ValueError, "already closed"):
            inventory.settle(self.db, "order-a", "release")

    def test_release_restores_availability_without_changing_on_hand(self):
        self.db.execute("BEGIN IMMEDIATE")
        inventory.reserve(self.db, "order-a", {"ROSE": 3})
        self.assertEqual(inventory.settle(self.db, "order-a", "release"), "released")
        self.assertEqual(inventory.settle(self.db, "order-a", "release"), "released")
        self.assertEqual(inventory.reserve(self.db, "order-b", {"ROSE": 3}), "reserved")
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], 3)

    def test_unlimited_allows_sales_without_stock_holds_or_deductions(self):
        self.db.execute("UPDATE catalog SET stock_quantity=-1 WHERE sku='ROSE'")
        inventory.reserve(self.db, 'unlimited', {'ROSE': 100})
        self.assertEqual(self.db.execute("SELECT count(*) FROM inventory_reservation_lines WHERE request_key='unlimited'").fetchone()[0], 0)
        inventory.settle(self.db, 'unlimited', 'consume')
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], -1)
        self.db.execute("UPDATE catalog SET stock_status='out-of-stock' WHERE sku='ROSE'")
        with self.assertRaisesRegex(ValueError, 'out of stock'):
            inventory.reserve(self.db, 'blocked', {'ROSE':1})

    def test_switch_to_unlimited_with_existing_hold_and_back(self):
        self.db.execute('BEGIN IMMEDIATE')
        inventory.reserve(self.db, 'existing', {'ROSE': 2})
        inventory.protect_catalog_change(self.db, 'ROSE', quantity=-1)
        self.db.execute("UPDATE catalog SET stock_quantity=-1 WHERE sku='ROSE'")
        with self.assertRaisesRegex(ValueError, 'reserved stock'):
            inventory.protect_catalog_change(self.db, 'ROSE', quantity=1)
        inventory.settle(self.db, 'existing', 'consume')
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], -1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM inventory_consumed_items WHERE request_key='existing'").fetchone()[0], 0)

    def test_failed_consume_can_be_rolled_back(self):
        self.db.execute("BEGIN IMMEDIATE")
        inventory.reserve(self.db, "order-a", {"ROSE": 2})
        self.db.execute("UPDATE catalog SET stock_quantity=1 WHERE sku='ROSE'")
        with self.assertRaisesRegex(ValueError, "Reserved stock changed"):
            inventory.settle(self.db, "order-a", "consume")
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], 3)

    def test_concurrent_orders_cannot_reserve_the_same_last_item(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "stock.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT)")
                db.execute("INSERT INTO catalog VALUES('ROSE',1,'in-stock')")
                inventory.migrate(db)
            def hold(key):
                with sqlite3.connect(path, timeout=5) as db:
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        inventory.reserve(db, key, {"ROSE": 1})
                        return True
                    except ValueError:
                        return False
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sum(pool.map(hold, ("first", "second"))), 1)

    def test_changed_website_draft_reconciles_only_when_stock_available(self):
        self.db.execute("CREATE TABLE storefront_requests(request_key TEXT,order_id INTEGER,status TEXT)")
        self.db.execute("CREATE TABLE order_items(entity_id INTEGER,sku TEXT,qty REAL)")
        self.db.execute("INSERT INTO storefront_requests VALUES('abc',1,'draft')")
        self.db.execute("INSERT INTO order_items VALUES(1,'ROSE',1)")
        inventory.reserve(self.db, "web:abc", {"ROSE": 2})
        self.assertEqual(inventory.consume_for_order(self.db,1), ["ROSE"])
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT quantity FROM inventory_reservation_lines WHERE request_key='web:abc'").fetchone()[0],1)

    def test_restock_options_find_website_and_posted_card_order_holds(self):
        self.db.execute("ALTER TABLE catalog ADD COLUMN name TEXT")
        self.db.execute("CREATE TABLE storefront_requests(request_key TEXT,order_id INTEGER,status TEXT)")
        self.db.execute("CREATE TABLE payments(id INTEGER,entity_id INTEGER)")
        self.db.execute("CREATE TABLE gateway_payment_attempts(checkout_key TEXT,ledger_key TEXT,status TEXT)")
        self.db.execute("INSERT INTO storefront_requests VALUES('web-key',1,'draft')")
        self.db.execute("INSERT INTO payments VALUES(7,2)")
        self.db.execute("INSERT INTO gateway_payment_attempts VALUES('card-key','payments:7','posted')")
        inventory.reserve(self.db,'web:web-key',{'ROSE':1})
        inventory.settle(self.db,'web:web-key','consume')
        inventory.reserve(self.db,'card:card-key',{'ROSE':1})
        inventory.settle(self.db,'card:card-key','consume')
        self.assertEqual(inventory.restock_options(self.db,1)[0]['reference'],'web:web-key')
        self.assertEqual(inventory.restock_options(self.db,2)[0]['reference'],'card:card-key')
