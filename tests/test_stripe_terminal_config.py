import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from contextlib import nullcontext

from app import stripe_terminal_config as readers


class StripeReaderConfigTest(unittest.TestCase):
    def test_private_file_and_one_reader_per_register(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'readers'
            config={'account_id':'acct_12345678','registers':{'1':'tmr_12345678'}}
            readers.save(path,config)
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.assertEqual(readers.read(path),config)
            with self.assertRaises(ValueError):
                readers.validate({**config,'registers':{'1':'tmr_12345678','2':'tmr_12345678'}})
            path.chmod(0o644)
            with self.assertRaises(ValueError):readers.read(path)


class StripeReaderRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_assignments_require_discovered_compatible_reader_and_active_register(self):
        from app import main
        request=SimpleNamespace(url=SimpleNamespace(scheme='https'),base_url='https://pos.example/',
            headers={'origin':'https://pos.example'})
        found={'readers':[{'id':'tmr_12345678','supported':True},
                          {'id':'tmr_87654321','supported':False}],'has_more':False}
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'test.db'
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE registers(id INTEGER,active INTEGER)')
                db.execute('INSERT INTO registers VALUES(1,1)')
            with patch.object(main,'SECRET_FILE',Path(tmp)/'session'), \
                 patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(path)), \
                 patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)), \
                 patch.object(main.stripe_settings,'lock',return_value=nullcontext()), \
                 patch.object(main,'stripe_reader_discovery',return_value=('acct_12345678',found)), \
                 patch.dict(main.os.environ,{'POS_STRIPE_UAT_TERMINAL':'1'}):
                body={'account_id':'acct_12345678','registers':{'1':'tmr_12345678'}}
                with patch.object(main,'json_object',new=AsyncMock(return_value=body)):
                    self.assertEqual((await main.stripe_test_readers_save(request))['ok'],True)
                self.assertEqual(readers.read(main.stripe_test_readers_path()),body)
                for invalid in ({**body,'account_id':'acct_87654321'},
                                {**body,'registers':{'1':'tmr_87654321'}},
                                {**body,'registers':{'2':'tmr_12345678'}}):
                    with patch.object(main,'json_object',new=AsyncMock(return_value=invalid)):
                        self.assertEqual((await main.stripe_test_readers_save(request)).status_code,400)
                self.assertEqual(readers.read(main.stripe_test_readers_path()),body)
