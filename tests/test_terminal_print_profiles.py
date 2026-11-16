import sqlite3
import unittest

from app import terminal_print_profiles as profiles


class TerminalPrintProfilesTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_terminal_profiles_are_independent_and_restore_assignments(self):
        one = profiles.create(self.db, "Front counter")
        two = profiles.create(self.db, "Back counter")
        self.assertEqual(one["mode"], "standard")
        printers = {"ticket": "Laser printer", "receipt": "Thermal printer"}
        profiles.update(self.db, one["terminal_id"], mode="configured", printers=printers)
        profiles.update(self.db, one["terminal_id"], mode="standard", printers=printers)
        self.assertEqual(profiles.get(self.db, one["terminal_id"])["printers"], printers)
        self.assertEqual(profiles.get(self.db, two["terminal_id"])["printers"], {})

    def test_list_and_rename_keep_profiles_and_assignments(self):
        first = profiles.create(self.db, "Z counter")
        second = profiles.create(self.db, "A counter")
        profiles.update(self.db, first["terminal_id"], mode="configured", printers={"proposal": "Office"})
        renamed = profiles.rename(self.db, first["terminal_id"], "  Front counter  ")
        self.assertEqual(renamed["name"], "Front counter")
        self.assertEqual(renamed["printers"], {"proposal": "Office"})
        self.assertEqual([row["terminal_id"] for row in profiles.list_profiles(self.db)],
                         [second["terminal_id"], first["terminal_id"]])
        with self.assertRaises(ValueError):
            profiles.rename(self.db, first["terminal_id"], "  ")

    def test_rejects_invalid_values(self):
        terminal = profiles.create(self.db, "Counter")
        with self.assertRaises(ValueError):
            profiles.update(self.db, terminal["terminal_id"], mode="bogus", printers={})
        with self.assertRaises(ValueError):
            profiles.update(self.db, terminal["terminal_id"], mode="standard", printers={"unknown": "printer"})
        with self.assertRaises(ValueError):
            profiles.update(self.db, terminal["terminal_id"], mode="standard", printers={"ticket": "bad\nname"})


if __name__ == "__main__":
    unittest.main()
