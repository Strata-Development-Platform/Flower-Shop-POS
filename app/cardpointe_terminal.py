"""Server-only CardPointe terminal connectivity; caller must enforce activation."""
import json
import re
from urllib.request import Request, build_opener
from urllib.error import URLError
if __package__:
    from .cardpointe import NoRedirect, GatewayUncertain, CardPointe
else:
    from cardpointe import NoRedirect, GatewayUncertain, CardPointe

class Terminal:
    def __init__(self, merchant_id, api_key, *, timeout=30, environment='uat'):
        if not isinstance(merchant_id,str) or not re.fullmatch(r"[0-9]{1,32}",merchant_id):
            raise ValueError("Invalid merchant ID.")
        if not isinstance(api_key,str) or not re.fullmatch(r"[!-~]{1,1024}",api_key):
            raise ValueError("Invalid terminal API key.")
        self.merchant_id=merchant_id
        self._key=api_key
        self._opener=build_opener(NoRedirect())
        self.timeout=timeout
        if environment not in ("uat","production"):
            raise ValueError("Invalid terminal environment.")
        self.environment=environment
        self.base=("https://bolt-uat.cardpointe.com/api/" if environment=="uat"
                   else "https://bolt.cardpointe.com/api/")

    @staticmethod
    def hsn(value):
        if not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9]{1,40}",value):
            raise ValueError("Invalid terminal serial number.")
        return value

    def _post(self, endpoint, payload, session=None, *, timeout=None):
        headers={"Authorization":self._key,"Content-Type":"application/json","Accept":"application/json"}
        if session is not None:
            if not isinstance(session,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}",session):
                raise ValueError("Invalid terminal session.")
            headers["x-cardconnect-sessionkey"]=session
        req=Request(self.base+endpoint,data=json.dumps({**payload,"merchantId":self.merchant_id}).encode(),
                    headers=headers,method="POST")
        try:
            with self._opener.open(req,timeout=self.timeout if timeout is None else timeout) as response:
                raw=response.read(1048577)
                header=response.headers.get("x-cardconnect-sessionkey","")
            if len(raw)>1048576:
                raise ValueError("Oversized response.")
            result=json.loads(raw) if raw.strip() else {}
            if isinstance(result,dict) and result.get("errorCode"):
                raise ValueError("Terminal error.")
            return result,header
        except (URLError,OSError,ValueError):
            raise GatewayUncertain("Terminal outcome unverified.") from None

    def list_terminals(self):
        result,_=self._post("v2/listTerminals",{})
        if not isinstance(result,list):
            raise GatewayUncertain("Unexpected terminal list.")
        return [self.hsn(value) for value in result]

    def connect(self, hsn):
        result,header=self._post("v2/connect",{"hsn":self.hsn(hsn),"force":"false"})
        key=header.split(";",1)[0].strip()
        if not isinstance(result,dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}",key):
            raise GatewayUncertain("Terminal session unavailable.")
        return key

    def ping(self, hsn, session):
        result,_=self._post("v2/ping",{"hsn":self.hsn(hsn)},session)
        if not isinstance(result,dict):
            raise GatewayUncertain("Terminal connectivity unverified.")
        return True

    def disconnect(self, hsn, session):
        result,_=self._post("v2/disconnect",{"hsn":self.hsn(hsn)},session)
        if not isinstance(result,dict):
            raise GatewayUncertain("Terminal disconnect unverified.")

    def authorize(self, hsn, session, *, cents, order_id):
        # Terminal amounts are submitted in minor currency units.
        CardPointe.amount(cents)
        CardPointe.segment(order_id)
        result,_=self._post("v4/authCard",{"hsn":self.hsn(hsn),"amount":str(cents),
            "orderId":order_id,"capture":"true","confirmAmount":"true",
            "includeSignature":"false","includePIN":"false","beep":"true"},session,timeout=180)
        if not isinstance(result,dict):
            raise GatewayUncertain("Terminal authorization unverified.")
        return result

    def cancel(self, hsn, session):
        result,_=self._post("v2/cancel",{"hsn":self.hsn(hsn)},session)
        if not isinstance(result,dict):
            raise GatewayUncertain("Terminal cancellation unverified.")
        # Cancellation is not proof that funds were not captured.
        return True
