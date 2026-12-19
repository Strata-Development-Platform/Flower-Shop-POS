"""Authenticated proposal catalog, recipes and staff documents."""
from contextlib import closing
from pathlib import Path
import importlib.util
import json
import tempfile
import unittest

import test_locations
from app import proposal_components as pc


class CaptureTest(unittest.TestCase):
    def test_both_indexes_required_and_detail_must_match(self):
        spec = importlib.util.spec_from_file_location("capture", "migration-tools/floranext/proposal_components_export.py")
        capture = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(capture)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root/"Supply.json").write_text("[]")
            (root/"Floral.json").write_text(json.dumps([{"name":"Rose","labels":["Pink, blush",""]}]))
            with self.assertRaises(ValueError):
                capture.assemble(root,"Fixture")
            panel = {"type":"Floral","name":"Rose","cost_for_all":"0.00","variations":[
                {"label":"Pink, blush","description":"Soft","cost":"1.20"},
                {"label":"","description":"","cost":"0.00"}]}
            (root/"Floral0.json").write_text(json.dumps(panel))
            self.assertEqual(capture.assemble(root,"Fixture")["components"],[panel])
            panel["variations"].reverse()
            (root/"Floral0.json").write_text(json.dumps(panel))
            with self.assertRaises(ValueError):
                capture.assemble(root,"Fixture")


class ComponentsTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.owner = self.pos.owner
        self.url = "/api/proposal-components"
        self.api = "/api/proposal/77"
        with closing(self.pos.main.get_rw()) as db, db:
            db.execute("""INSERT INTO proposals(entity_id,source,title,labor,tax_percentage,subtotal,
                       tax_amount,grand_total,total_paid_amount,location_id,status)
                       VALUES(77,'clone','Party',0,0,0,0,0,0,1,0)""")
        self.entry = {"name": "Rose", "type": "Floral", "cost_for_all": "0.00",
                      "variations": [{"label": "Blush", "description": "Fragrant", "cost": "1.20"}]}
        self.recipe = {"notes": "Staff notes <test>", "rates": {"floral": "3.50", "supply": "2.00", "labor": "25.00"},
                       "lines": [{"key": "abc-0", "name": "Rose", "type": "Floral", "label": "Blush",
                                  "description": "Fragrant", "cost": "1.20", "qty": "2.50"}]}

    def catalog(self):
        return self.pos.get(self.owner, self.url)

    def change(self, action, status=200, **body):
        return self.pos.post(self.owner, self.url, {"action": action, "revision": self.catalog()["revision"], **body}, status)

    def item(self):
        return self.pos.post(self.owner, self.api+"/items", {"name":"Bouquet","qty":"2","price":"50","recipe":self.recipe})["id"]

    def test_permissions_and_stale_changes(self):
        clerk, _, _ = self.pos.add_staff("salesonly", [(1,"sales")])
        self.pos.get(clerk,self.url,403)
        previous = self.catalog()["revision"]
        self.pos.post(clerk, self.url, {"action":"add", "revision":previous, "component":self.entry}, 403)
        designer, _, _ = self.pos.add_staff("eventsuser", [(1,"events")])
        self.assertFalse(self.pos.get(designer,self.url)["can_administer"])
        self.assertTrue(self.catalog()["can_administer"])
        for action in ("preview", "import", "rates", "unexpected"):
            self.pos.post(designer, self.url, {"action": action, "revision":previous, "confirmed": True,
                                               "rates":self.recipe["rates"]}, 403)
        self.change("add",component=self.entry)
        key = self.catalog()["components"][0]["id"]
        self.pos.post(designer, self.url, {"action":"remove", "id":key, "revision":previous}, 409)
        self.change("rates",409,revision=previous,rates=pc.DEFAULTS)
        self.change("rates",rates=self.recipe["rates"])
        self.assertEqual(self.catalog()["rates"],self.recipe["rates"])

    def test_events_user_manages_components_and_varieties_in_both_lists(self):
        user, _, _ = self.pos.add_staff("eventeditor", [(1, "events")])

        def edit(action, **changes):
            revision = self.pos.get(user, self.url)["revision"]
            self.pos.post(user, self.url, {"action":action, "revision":revision, **changes})
            return self.catalog()["components"]

        for kind, name in (("Floral","Rose"), ("Supply","Ribbon")):
            row = dict(self.entry, type=kind, name=name)
            key = edit("add", component=row)[0]["id"]
            other = {"label":"Blue", "cost":"2.45", "description":"Extra"}
            row["variations"] = [*row["variations"], other]
            self.assertEqual(edit("edit", id=key, component=row), [dict(row, id=key)])
            row.update(name=name+" premium", variations=[dict(other, cost="3.55")])
            self.assertEqual(edit("edit", id=key, component=row), [dict(row, id=key)])
            self.assertEqual(edit("remove", id=key), [])
            with closing(self.pos.main.get_db()) as db:
                actions = db.execute("SELECT field FROM audit_log WHERE tbl='proposal_components' "
                                     "AND row_id=? ORDER BY rowid", (key,)).fetchall()
                self.assertEqual([x[0] for x in actions], ["add","edit","edit","remove"])

    def test_import_preview_preserves_duplicates_and_blank_labels(self):
        second = dict(self.entry,variations=[{"label":"","cost":"0.00"}])
        pkg = {"format":pc.FORMAT,"shop":"Fixture","components":[self.entry,second,self.entry]}
        preview=self.change("preview",package=pkg)
        self.assertEqual((preview["add"],preview["variations"],len(preview["overlaps"])),(3,3,2))
        self.change("import",400,package=pkg)
        self.assertFalse(self.catalog()["components"])
        self.change("import",package=pkg,confirmed=True)
        self.change("import",package=pkg,confirmed=True)
        entries=self.catalog()["components"]
        self.assertEqual(len(entries),3)
        self.assertEqual(entries[1]["variations"][0]["label"],"")
        self.assertEqual(len(set(x["id"] for x in entries)),3)
        self.change("import",400,package=dict(pkg,components=[self.entry,dict(second,type="Invalid")]),confirmed=True)
        self.assertEqual(self.catalog()["components"],entries)

    def test_history_shopping_list_and_customer_privacy(self):
        self.change("add",component=self.entry)
        key=self.catalog()["components"][0]["id"]
        first=self.item()
        self.item()
        self.change("edit",id=key,component=dict(self.entry,name="Changed"))
        self.change("remove",id=key)
        item=self.pos.get(self.owner,self.api+"/sections")["items"][0]
        self.assertEqual(item["recipe"],self.recipe)
        self.assertEqual(self.pos.get(self.owner,self.api)["grand_total"],200)
        def document(kind):
            r=self.owner.get("/print/proposal/77/"+kind)
            self.assertEqual(r.status_code,200)
            return r.text
        self.assertIn("Blush · Fragrant × 10",document("shopping-list"))
        self.assertIn("Staff notes &lt;test&gt;",document("worksheet"))
        for kind in ["contract","itemized"]:
            html=document(kind)
            self.assertNotIn("Staff notes",html)
            self.assertNotIn("Blush",html)
        path=self.api+"/items/"+str(first)
        self.pos.post(self.owner,path,{"recipe":None},409)
        self.pos.post(self.owner,path,{"description":"New description"})
        self.assertEqual(self.pos.get(self.owner,self.api+"/sections")["items"][0]["recipe"],self.recipe)
        self.pos.post(self.owner,path,{"recipe":None,"previous_recipe":self.recipe})
        self.assertIn("Blush · Fragrant × 5",document("shopping-list"))

    def test_recipe_alone_preserves_source_rounding(self):
        iid=self.item()
        with closing(self.pos.main.get_rw()) as db, db:
            db.execute("UPDATE proposal_items SET row_total=99.99 WHERE id=?", (iid,))
        self.pos.post(self.owner,self.api+"/items/"+str(iid),{"recipe":None,"previous_recipe":self.recipe})
        self.assertEqual(self.pos.get(self.owner,self.api+"/sections")["items"][0]["row_total"],99.99)

    def test_reject_invalid_cost_or_qty_before_write(self):
        for value in ["-1","NaN","0.001",""]:
            self.change("add",400,component=dict(self.entry,cost_for_all=value))
        bad=dict(self.recipe,lines=[dict(self.recipe["lines"][0],qty=0)])
        self.pos.post(self.owner,self.api+"/items",{"name":"Bad","price":10,"recipe":bad},400)
        self.assertFalse(self.pos.get(self.owner,self.api+"/sections")["items"])

    def test_catalog_and_recipe_backup_roundtrip(self):
        with closing(self.pos.main.get_rw()) as db, db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        self.change("add",component=self.entry)
        iid=self.item()
        path="/api/admin/backup/"
        query="?category=records&category=branding"
        saved=self.owner.get(path+"download"+query)
        self.assertEqual(saved.status_code,200)
        self.change("remove",id=self.catalog()["components"][0]["id"])
        self.pos.post(self.owner,self.api+"/items/"+str(iid)+"/delete",{})
        headers={"Content-Type":"application/zip"}
        preview=self.owner.post(path+"preview",content=saved.content,headers=headers)
        self.assertEqual(preview.status_code,200,preview.text)
        headers.update({"X-POS-Restore":"replace","X-POS-Backup-Digest":preview.json()["digest"]})
        restored=self.owner.post(path+"restore"+query,content=saved.content,headers=headers)
        self.assertEqual(restored.status_code,200,restored.text)
        with closing(self.pos.main.get_db()) as db:
            self.assertEqual(pc.catalog(db)["components"][0]["name"],"Rose")
            self.assertEqual(self.pos.main.read_proposal_items(db,77)[1][0]["recipe"],self.recipe)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
