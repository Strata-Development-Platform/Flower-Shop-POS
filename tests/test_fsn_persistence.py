"""FSN survives source relocation, changed host defaults and session-key paths."""
from contextlib import closing
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_locations
from app import fsn


class FsnPersistenceTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host = {'POS_FSN_ENVIRONMENT': 'production', 'POS_FSN_API_TOKEN': '',
                     'POS_FSN_DEVELOPMENT_API_TOKEN': '', 'POS_FSN_PRODUCTION_API_TOKEN': '',
                     'POS_SECRET': str(self.root / 'old-source' / 'session.key')}
        self.enterContext(patch.dict(os.environ, self.host))
        self.pos.post(self.owner, '/api/settings', {'fsn_enabled': True, 'fsn_environment': '',
            'fsn_alert_enabled': False, 'fsn_alert_sound': 'shop-alarm', 'fsn_alert_volume': 'maximum', 'fsn_live_wire_out': True})

    def restart(self, **environment):
        changed = {**self.host, 'POS_FSN_ENVIRONMENT': 'development',
                   'POS_SECRET': str(self.root / 'new-source' / 'session.key'), **environment}
        with patch.dict(os.environ, changed):
            # Repeat the real additive startup migration through new DB connections.
            with closing(self.main.get_rw()) as db, db:
                self.main.db_schema.initialize(db)
            with closing(self.main.get_rw()) as db, db:
                self.main.db_schema.initialize(db)
            return self.pos.get(self.owner, '/api/settings/fsn')

    def assert_preserved(self, result):
        self.assertEqual(result['environment'], 'production')
        self.assertEqual(result['environment_override'], 'production')
        self.assertTrue(result['configured'])
        self.assertTrue(result['enabled'])
        self.assertTrue(result['live_wire_out'])
        self.assertEqual(result['alert_sound'], 'shop-alarm')
        self.assertFalse(result['alert_enabled'])
        self.assertEqual(result['alert_volume'], 'maximum')
        self.assertEqual(fsn.token_for_environment('production', self.main.get_db), 'fixture-persistent-token')
        self.assertNotIn('fixture-persistent-token', str(result))

    def test_verified_token_creates_missing_environment_setting_and_survives_source_reinstall(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("DELETE FROM settings WHERE key='fsn_environment'")
        with patch.object(fsn, 'call_fsn', side_effect=[{'token': 'fixture-persistent-token'}, {'active': True}]):
            fsn.get_and_save_token(self.main.get_db, self.main.get_rw, 'production', 'fixture-account', 'fixture-password')
        result = self.restart()
        self.assert_preserved(result)
        self.assertEqual(result['username'], 'fixture-account')

    def test_older_database_recovers_environment_before_new_host_credentials_are_imported(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO fsn_tokens(environment,token,username) VALUES('production','fixture-persistent-token','saved-account')")
            db.execute("DELETE FROM settings WHERE key='fsn_environment'")
        result = self.restart(POS_FSN_DEVELOPMENT_API_TOKEN='new-host-development-token')
        self.assert_preserved(result)
        self.assertEqual(result['username'], 'saved-account')

    def test_explicit_selection_and_both_tokens_win_over_redeployment_defaults(self):
        self.pos.post(self.owner, '/api/settings', {'fsn_environment': 'production'})
        with closing(self.main.get_rw()) as db, db:
            db.executemany('INSERT INTO fsn_tokens(environment,token,username) VALUES(?,?,?)', [
                ('production', 'fixture-persistent-token', 'saved-account'), ('development', 'old-development-token', 'test-account')])
        result = self.restart(POS_FSN_PRODUCTION_API_TOKEN='replacement-must-not-win', POS_FSN_DEVELOPMENT_API_TOKEN='replacement-development')
        self.assert_preserved(result)
        self.assertEqual(fsn.token_for_environment('development', self.main.get_db), 'old-development-token')

    def test_legacy_file_is_imported_once_and_no_longer_required_after_reinstall(self):
        path = fsn.token_path('production')
        path.parent.mkdir(parents=True)
        path.write_text('fixture-persistent-token')
        with closing(self.main.get_rw()) as db, db:
            fsn.migrate(db)
        path.unlink()
        self.assert_preserved(self.restart())

    def test_disabled_integration_stays_disabled_and_empty_token_is_not_configured(self):
        self.pos.post(self.owner, '/api/settings', {'fsn_enabled': False, 'fsn_environment': 'production'})
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO fsn_tokens(environment,token) VALUES('production','')")
        result = self.restart()
        self.assertFalse(result['configured'])
        self.assertFalse(result['enabled'])
        self.assertEqual(result['environment'], 'production')


class SourceLauncherPersistenceTest(unittest.TestCase):
    def test_generated_launcher_respects_existing_database_path_and_has_safe_default(self):
        import install
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'new source install'
            (root / 'app').mkdir(parents=True)
            (root / '.venv' / 'bin').mkdir(parents=True)
            python = root / '.venv' / 'bin' / 'python'
            python.write_text('#!/bin/sh\nprintf "%s\\n" "$POS_DB"\n')
            python.chmod(0o700)
            runner = root / 'run-pos'
            runner.write_text(install.RUNNER.format(demo=0))
            env = dict(os.environ, POS_DB=str(Path(directory) / 'persistent shop' / 'pos.sqlite'))
            output = subprocess.check_output(['sh', str(runner)], env=env, text=True).strip()
            self.assertEqual(output, env['POS_DB'])
            env.pop('POS_DB')
            output = subprocess.check_output(['sh', str(runner)], env=env, text=True).strip()
            self.assertEqual(output, str(root / 'data' / 'pos.sqlite'))
