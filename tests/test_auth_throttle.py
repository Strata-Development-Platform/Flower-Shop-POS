import sqlite3
import unittest

from app import auth_throttle


class AuthThrottleTest(unittest.TestCase):
    def test_shared_window_and_expiration(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for _ in range(auth_throttle.LIMIT):
            self.assertTrue(auth_throttle.reserve(db, "client-a", now=1000))
        self.assertFalse(auth_throttle.reserve(db, "client-a", now=1000))
        self.assertTrue(auth_throttle.reserve(db, "client-b", now=1000))
        self.assertTrue(auth_throttle.reserve(db, "client-a", now=1000 + auth_throttle.WINDOW))
