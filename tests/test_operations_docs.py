"""Keep operational references shippable and exercise the documented SQLite recipe."""
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest

from src.init_clean import initialize

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ("AGENTS.md", "agent.md", "docs/operations.md", "docs/maintenance.md",
          "docs/backup-restore.md", "docs/issues-and-resolutions.md", "docs/clean-install.md")


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def shell_examples(name):
    return re.findall(r"^```sh\n(.*?)^```", read(name), flags=re.DOTALL | re.MULTILINE)


class OperationsDocumentationTest(unittest.TestCase):
    def test_runbooks_and_local_references_ship_together(self):
        shipped = set(read("src/clean_release_files.txt").splitlines())
        self.assertIn("agent.md", read("README.md"))
        for page in (*GUIDES, "migration-tools/floranext/AGENTS.md"):
            self.assertIn(page, shipped)
            for link in re.findall(r"\]\(([^)]+)\)", read(page)):
                if link.startswith("https://"):
                    continue
                path, _, fragment = link.partition("#")
                target = ((ROOT / page).parent / path).resolve().relative_to(ROOT).as_posix() if path else page
                with self.subTest(page=page, link=link):
                    self.assertIn(target, shipped)
                    self.assertTrue((ROOT / target).is_file())
                    if fragment:
                        headers = re.findall(r"^#+ (.+)$", read(target), re.MULTILINE)
                        slugs = {re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headers}
                        self.assertIn(fragment, slugs)

    def test_operator_command_index_and_shell_syntax(self):
        index = read("docs/maintenance.md").split("## Command index")[1]
        for name in read("src/clean_release_files.txt").splitlines():
            if name.startswith("src/") and name.endswith(".py") and "__main__" in read(name):
                self.assertIn("src." + Path(name).stem, index)
        for page in GUIDES:
            for example in shell_examples(page):
                subprocess.run(["sh", "-n"], input=example, text=True, check=True)

    def test_every_settings_panel_has_a_maintenance_entry(self):
        source = read("app/static/app.js").split("const SETTINGS_PANELS = [", 1)[1].split("];", 1)[0]
        panels = re.findall(r'\["[^"]+",\s*"([^"]+)"\]', source)
        self.assertTrue(panels)
        guide = read("docs/maintenance.md").split("## Settings by panel")[1].split("## Administrator workflows")[0]
        for panel in panels:
            self.assertIn(f"| {panel} |", guide)

    def test_documented_backup_includes_committed_wal_and_refuses_overwrite(self):
        backup, verify = shell_examples("docs/backup-restore.md")
        with TemporaryDirectory() as temp:
            source = Path(temp).resolve() / "live shop.sqlite"
            target = source.with_name("checked copy.sqlite")
            initialize(source)
            env = dict(os.environ, SOURCE_DB=str(source), BACKUP_DB=str(target), STAGED_DB=str(target))

            def run(example):
                return subprocess.run(["sh"], input=example, text=True, capture_output=True, cwd=temp,
                                      env=env, timeout=30)

            with closing(sqlite3.connect(source)) as db:
                self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
                db.execute("PRAGMA wal_autocheckpoint=0")
                db.execute("INSERT INTO meta(k,v) VALUES('cutover_test','committed')")
                db.commit()
                db.execute("UPDATE meta SET v='unsaved' WHERE k='cutover_test'")
                result = run(backup)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                with closing(sqlite3.connect(target)) as copy:
                    row = copy.execute("SELECT v FROM meta WHERE k='cutover_test'").fetchone()
                    self.assertEqual(row[0], "committed")
                db.rollback()
            result = run(verify)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "ok")
            before = target.read_bytes()
            self.assertNotEqual(run(backup).returncode, 0)
            self.assertEqual(target.read_bytes(), before)
            target.write_bytes(b"broken rehearsal copy")
            self.assertNotEqual(run(verify).returncode, 0)
