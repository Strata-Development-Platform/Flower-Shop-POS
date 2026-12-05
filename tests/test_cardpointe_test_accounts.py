import sqlite3
import unittest
from types import SimpleNamespace
from app import cardpointe_test_accounts as accounts, customer_accounts, store_credit


class DedicatedSandboxAccountTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''CREATE TABLE customers(customer_id INTEGER PRIMARY KEY,name TEXT);
            CREATE TABLE orders(entity_id INTEGER PRIMARY KEY,customer_id INTEGER);
            INSERT INTO customers VALUES(1,'Existing customer');''')
        accounts.initialize(self.db)
        self.db.commit()
        self.pos=SimpleNamespace(create_customer_record=self.create_customer,now_iso=lambda:'2026-12-05',audit=lambda *_:None)

    def create_customer(self,db,profile):
        return db.execute('INSERT INTO customers(name) VALUES(?)',(profile['name'],)).lastrowid

    def test_only_new_synthetic_accounts_are_designated(self):
        self.db.execute('BEGIN IMMEDIATE')
        result=accounts.create(self.pos,self.db,'Test shop',1)
        self.db.commit()
        self.assertFalse(accounts.is_test_account(self.db,1))
        self.assertTrue(accounts.is_test_account(self.db,result['customer_id']))
        self.assertTrue(result['name'].startswith('SANDBOX TEST - '))
        with self.assertRaises(ValueError):
            customer_accounts.merge(self.db,1,result['customer_id'])

    def test_only_explicitly_recorded_test_orders_can_be_paid(self):
        self.db.execute('BEGIN IMMEDIATE')
        cid=accounts.create(self.pos,self.db,'Flowers',1)['customer_id']
        self.db.execute('INSERT INTO orders VALUES(7,?),(8,1)',(cid,))
        accounts.record_order(self.db,cid,7)
        accounts.validate_allocations(self.db,cid,[{'entity_id':7}])
        for customer,allocations in [(1,[{'entity_id':8}]),(cid,[{'entity_id':8}]),(cid,[])]:
            with self.assertRaises(ValueError):
                accounts.validate_allocations(self.db,customer,allocations)
        self.db.rollback()

    def test_test_accounts_cannot_accumulate_store_credit(self):
        self.db.execute('BEGIN IMMEDIATE')
        cid=accounts.create(self.pos,self.db,'No credit',1)['customer_id']
        with self.assertRaisesRegex(ValueError,'Store credit is not available'):
            store_credit.post(self.pos,self.db,cid,100,source_key='test',reference='test',method='cash')
        self.db.rollback()
