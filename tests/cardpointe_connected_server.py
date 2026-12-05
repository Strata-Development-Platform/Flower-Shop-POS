"""Isolated synthetic POS for browser-to-CardPointe UAT checks."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_retail_register import RetailRegisterTest
from app import cardpointe_settings

class SimulatedGateway:
    def __init__(self, site, merchant_id, username, password):
        self.merchant_id = merchant_id
        self.base = f"https://{site}.cardconnect.com/cardconnect/rest/"
        self.order = None
        self.cents = None
    def authorize(self, *, token, cents, order_id, capture, expiry=None, **kwargs):
        if len(token) != 16 or not token.startswith("9") or expiry != "0130":
            raise ValueError("Hosted test token or normalized expiration was not received.")
        self.order, self.cents = order_id, cents
        return {"retref":"123456789012", "merchid":self.merchant_id}
    def inquire(self, retref):
        return {"retref":retref, "merchid":self.merchant_id, "orderId":self.order,
                "respstat":"A", "amount":f"{self.cents/100:.2f}", "setlstat":"Queued for Capture"}

case = RetailRegisterTest("test_guest_cash_sale_change_and_idempotency_preserve_totals")
case.setUp()
case.setup_register()
base = Path(case.main.DB).parent
case.enterContext(patch.object(case.main, "CARDPOINTE_CONFIG", base / "cardpointe"))
live_credentials = os.environ.get("UAT_CREDENTIAL_FILE")
if live_credentials:
    import json
    credentials = json.loads(Path(live_credentials).read_text())
    original_reserve = case.main.gateway_attempts.reserve_uat
    def tracked_reserve(*args, **kwargs):
        row = original_reserve(*args, **kwargs)
        print("UAT attempt reference:", row["id"], flush=True)
        return row
    case.enterContext(patch.object(case.main.gateway_attempts, "reserve_uat", tracked_reserve))
else:
    credentials = {"site":"fts-uat", "merchant_id":"123456789012", "username":"fixture", "password":"fixture"}
    case.enterContext(patch.object(case.main.cardpointe, "CardPointe", SimulatedGateway))
os.environ["POS_CARDPOINTE_UAT_PREVIEW"] = "1"
os.environ["POS_CARDPOINTE_UAT_SUBMIT"] = "1"
cardpointe_settings.save(case.main.CARDPOINTE_CONFIG, "uat", credentials)
session = case.owner.cookies.get(case.main.COOKIE)
session_file = Path(os.environ["UAT_SESSION_FILE"])
session_file.write_text(session, encoding="utf-8")
session_file.chmod(0o600)

if __name__ == "__main__":
    import uvicorn
    try:
        uvicorn.run(case.main.app, host="127.0.0.1", port=18443,
                    ssl_keyfile=os.environ["UAT_TLS_KEY"], ssl_certfile=os.environ["UAT_TLS_CERT"],
                    access_log=False, log_level="warning")
    finally:
        case.doCleanups()
