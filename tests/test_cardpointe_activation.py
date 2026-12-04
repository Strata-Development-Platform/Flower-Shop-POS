import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from app import cardpointe_activation as activation, cardpointe_settings as settings

class ActivationTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)/"gateway"
        self.credentials={"merchant_id":"123","site":"example","username":"test","password":"test-key"}
        settings.save(self.base,"production",self.credentials)
        self.env={"POS_CARDPOINTE_QUALIFIED_MERCHANT":"123","POS_CARDPOINTE_QUALIFIED_SITE":"example",
                  "POS_CARDPOINTE_PRODUCTION_ALLOWED":"1"}

    def test_credentials_and_environment_do_not_enable_without_admin_choice(self):
        self.assertFalse(activation.status(self.base,self.env,ready=True)["enabled"])
        self.assertFalse(activation.status(self.base,self.env)["qualified"])
        with self.assertRaises(ValueError):
            activation.save(self.base,self.env,enabled=True,allow_external=False)

    def test_qualified_admin_choice_and_runtime_kill_switch(self):
        state=activation.save(self.base,self.env,enabled=True,allow_external=False,ready=True)
        self.assertTrue(state["enabled"])
        self.assertFalse(state["allow_external"])
        self.assertEqual(activation.path_for(self.base).stat().st_mode&0o777,0o600)
        self.assertFalse(activation.status(self.base,{},ready=True)["enabled"])
        self.assertFalse(activation.status(self.base,self.env,demo=True,ready=True)["enabled"])
        self.assertFalse(activation.status(self.base,self.env,ready=False)["enabled"])
        self.assertFalse(activation.save(self.base,self.env,enabled=False,allow_external=True,ready=True)["enabled"])

    def test_merchant_change_invalidates_activation(self):
        activation.save(self.base,self.env,enabled=True,allow_external=True,ready=True)
        settings.save(self.base,"production",{**self.credentials,"merchant_id":"456"})
        self.assertFalse(activation.status(self.base,self.env,ready=True)["enabled"])
