"""The script face belongs only to the two customer card texts."""
import base64
from contextlib import closing
from html import unescape
import unittest

import test_locations
from app import order_ticket, terminal_print_api


class TicketCardFontsTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.addCleanup(self.pos.doCleanups)
        self.pos.setUp()
        self.owner = self.pos.owner

    def settings(self):
        return {row["key"]: row for row in self.pos.get(self.owner, "/api/settings")}

    def test_only_admins_can_set_the_two_card_fonts_and_sizes_independently(self):
        rows = self.settings()
        standard = {"arial", "times", "georgia", "verdana"}
        self.assertEqual(set(dict(rows["ticket_shop_font"]["options"])), standard)
        for key in ("ticket_ack_font", "ticket_message_font"):
            self.assertEqual(set(dict(rows[key]["options"])), standard | {"great_vibes"})
            self.assertIn("Great Vibes", rows[key]["families"]["great_vibes"])
        cashier, _, _ = self.pos.add_staff("card-cashier", [(1, "sales")])
        choices = {"ticket_ack_font": "great_vibes", "ticket_ack_size": "18",
                   "ticket_message_font": "georgia", "ticket_message_size": "16"}
        self.pos.post(cashier, "/api/settings", choices, 403)
        self.pos.post(self.owner, "/api/settings", choices)
        for invalid in ({"ticket_shop_font": "great_vibes"}, {"ticket_ack_font": "Georgia; color:red"},
                        {"ticket_message_font": "unknown"}, {"ticket_ack_size": 21}, {"ticket_message_size": 7}):
            self.pos.post(self.owner, "/api/settings", invalid, 400)
        saved = self.settings()
        self.assertEqual({key: saved[key]["value"] for key in choices}, choices)
        self.assertEqual(saved["ticket_shop_font"]["value"], rows["ticket_shop_font"]["value"])
        test = self.owner.get("/print/ticket-test")
        self.assertEqual(test.status_code, 200)
        for token in ("--ack-font:'Great Vibes'", "--ack-weight:normal", "--ack-size:18pt",
                      "--message-font:Georgia, serif", "--message-size:16pt", "--shop-font:Arial, sans-serif"):
            self.assertIn(token, unescape(test.text))

    def test_embedded_font_is_included_once_only_for_script_card_prints(self):
        pos = self.pos.main
        with closing(pos.get_db()) as db:
            regular = terminal_print_api.embed_assets(pos, db, order_ticket.calibration_ticket({}))
            self.assertNotIn("data:font/", regular)
            for cards in ({"ticket_ack_font": "great_vibes"}, {"ticket_message_font": "great_vibes"},
                          {"ticket_ack_font": "great_vibes", "ticket_message_font": "great_vibes"}):
                source = order_ticket.calibration_ticket(cards)
                self.assertEqual(source.count("/static/card-fonts.css"), 1)
                inline = terminal_print_api.embed_assets(pos, db, source)
                self.assertNotIn("/static/card-fonts.css", inline)
                self.assertNotIn("/static/fonts/", inline)
                marker = "data:font/woff2;base64,"
                self.assertEqual(inline.count(marker), 1)
                data = base64.b64decode(inline.split(marker)[1].split('"')[0], validate=True)
                self.assertEqual(data, (pos.APP / "static/fonts/great-vibes.woff2").read_bytes())
                self.assertIn("--shop-font:Arial, sans-serif", inline)
