import unittest
from unittest.mock import patch
from app.cardpointe_terminal import Terminal
from app.cardpointe import GatewayUncertain

class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.terminal = Terminal("123456","test-key")

    def test_fixed_uat_host(self):
        self.assertEqual(self.terminal.base,"https://bolt-uat.cardpointe.com/api/")

    def test_invalid_credentials(self):
        for merchant,key in (("bad","test"),("123","bad\nkey"),("123","")):
            with self.assertRaises(ValueError):
                Terminal(merchant,key)

    def test_discover(self):
        with patch.object(self.terminal,"_post",return_value=(["123ABC"],"")) as post:
            self.assertEqual(self.terminal.list_terminals(),["123ABC"])
            post.assert_called_once_with("v2/listTerminals",{})

    def test_non_forced_connect(self):
        with patch.object(self.terminal,"_post",return_value=({},"session-123")) as post:
            self.assertEqual(self.terminal.connect("123ABC"),"session-123")
            post.assert_called_once_with("v2/connect",{"hsn":"123ABC","force":"false"})

    def test_missing_session(self):
        with patch.object(self.terminal,"_post",return_value=({},"")):
            with self.assertRaises(GatewayUncertain):
                self.terminal.connect("123ABC")

    def test_session_commands(self):
        with patch.object(self.terminal,"_post",return_value=({},"")) as post:
            self.assertTrue(self.terminal.ping("123ABC","session-123"))
            post.assert_called_once_with("v2/ping",{"hsn":"123ABC"},"session-123")
            self.terminal.disconnect("123ABC","session-123")
            post.assert_called_with("v2/disconnect",{"hsn":"123ABC"},"session-123")

    def test_invalid_serial_never_sent(self):
        with patch.object(self.terminal,"_post") as post:
            with self.assertRaises(ValueError):
                self.terminal.connect("../other")
            post.assert_not_called()


class TerminalEnvironmentTests(unittest.TestCase):
    def test_explicit_production_host(self):
        terminal=Terminal("123456","test-key",environment="production")
        self.assertEqual(terminal.base,"https://bolt.cardpointe.com/api/")
        self.assertEqual(terminal.environment,"production")
        with self.assertRaises(ValueError):
            Terminal("123456","test-key",environment="invalid")
