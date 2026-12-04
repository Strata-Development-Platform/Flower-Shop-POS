import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import stripe_settings


class StripeSettingsTest(unittest.TestCase):
    def test_test_only_private_file_and_secret_validation(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'stripe'
            keys={'publishable_key':'pk_test_12345678','secret_key':'sk_test_12345678'}
            stripe_settings.save(path,keys)
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.assertEqual(stripe_settings.read(path),keys)
            with self.assertRaises(ValueError):stripe_settings.save(path,{**keys,'secret_key':'sk_live_12345678'})
            self.assertEqual(stripe_settings.read(path),keys)
            path.chmod(0o644)
            with self.assertRaises(ValueError):stripe_settings.read(path)


class StripeRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_admin_same_origin_and_secret_redaction(self):
        from app import main
        from fastapi.responses import JSONResponse
        with TemporaryDirectory() as tmp:
            secret_path=Path(tmp)/'session'
            request=SimpleNamespace(url=SimpleNamespace(scheme='https'),base_url='https://pos.example/',
                headers={'origin':'https://pos.example'})
            keys={'publishable_key':'pk_test_12345678','secret_key':'sk_test_12345678'}
            with patch.object(main,'SECRET_FILE',secret_path),patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)), \
                 patch.object(main,'json_object',new=AsyncMock(return_value=keys)):
                denied=SimpleNamespace(url=SimpleNamespace(scheme='http'),base_url='http://pos.example/',headers={})
                self.assertEqual((await main.stripe_test_settings_save(denied)).status_code,403)
                saved=await main.stripe_test_settings_save(request)
                self.assertEqual(saved.status_code,200)
                result=await main.stripe_test_settings_get(request)
                data=json.loads(result.body)
                self.assertTrue(data['configured'])
                self.assertFalse(data['live_enabled'])
                self.assertNotIn('secret_key',data)
                self.assertNotIn(keys['secret_key'],result.body.decode())
                self.assertEqual(result.headers['cache-control'],'no-store')
                with patch.object(main.stripe_gateway,'StripeTestGateway') as gateway:
                    verified=await main.stripe_test_settings_connection(request)
                    self.assertEqual(verified.status_code,200)
                    self.assertFalse(json.loads(verified.body)['charged'])
                    gateway.return_value.test_connection.assert_called_once_with()
            with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=JSONResponse({'error':'admin'},403))):
                self.assertEqual((await main.stripe_test_settings_get(request)).status_code,403)
