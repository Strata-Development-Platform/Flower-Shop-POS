"""Integration checks with disposable shops only."""
from contextlib import closing
import os
from unittest.mock import patch
import unittest

import test_storefront
from tools.audit_storefront import audit


class SeoTest(unittest.TestCase):
    def setUp(self):
        fixture = test_storefront.StorefrontTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.api, self.main, self.client = fixture.api, fixture.main, fixture.guest
        self.origin = "https://flowers.example.test"
        self.enterContext(patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC":"1",
            "POS_STOREFRONT_ORIGIN":self.origin, "POS_STOREFRONT_ALIASES":"old.example.test",
            "POS_STOREFRONT_DESIGN":"virginia-heritage"}))
        self.draft = {"shop":{"name":"Sample", "phone":"5551234", "website_url":self.origin,
                               "heritage_layout":"bloom"}}

    def publish(self, count=1):
        with closing(self.main.get_rw()) as db, db:
            db.executemany("INSERT INTO catalog(fn_id,sku,name,price) VALUES(?,?,?,10)",
                           [(str(i), f"SKU{i}", f"Flower {i}") for i in range(count)])
        self.draft.setdefault("products", [{"sku":f"SKU{i}", "fn_id":str(i)} for i in range(count)])
        self.api("PUT", body={"revision":0,"draft":self.draft})
        self.api("POST", "/publish", {"revision":1})
        self.api("POST", "/activation", {"revision":2,"enabled":True})

    def test_audit(self):
        self.publish()
        def fetch(url, method="GET"):
            return self.client.request(method, url)
        report = audit(self.origin, fetch, ["/products/flower-0/"], ["https://old.example.test"])
        self.assertEqual(report["errors"], [])
        self.assertNotIn("/checkout/", report["pages"])
        self.assertIn("missing from sitemap /products/missing/",
                      audit(self.origin, fetch, ["/products/missing/"])["errors"])
        for path in ("/api/admin/storefront/preview/", "/checkout/", "/timeclock", "/api/orders",
                     "/customer/account/", "/storefront.json", "/nonexistent", "/website-visitor/history"):
            result = self.client.get(path)
            self.assertIn("noindex", result.headers["x-robots-tag"], path)
            self.assertIn("no-store", result.headers["cache-control"], path)
