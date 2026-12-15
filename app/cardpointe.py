"""Server-side CardPointe Gateway transport. No ledger writes or automatic retries."""
import base64
import json
import re
import socket
import ssl
from decimal import Decimal
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode

class GatewayUncertain(RuntimeError):
    """A request may have reached the processor; reconcile before retrying."""

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_billing(billing):
    """Allow only documented billing fields, never raw payment or recipient data."""
    limits = {"name": 30, "address": 30, "address2": 30, "city": 30,
              "region": 20, "postal": 9, "country": 2}
    required = set(limits) - {"address2"}
    if not isinstance(billing, dict) or not required <= set(billing) or set(billing) - set(limits):
        raise ValueError("Enter the complete cardholder billing address.")
    result = {}
    for key, limit in limits.items():
        value = billing.get(key, "")
        if not isinstance(value, str) or (value and not value.isprintable()):
            raise ValueError("Enter valid cardholder billing details.")
        value = value.strip()
        if len(value) > limit or (key in required and not value):
            raise ValueError(f"Enter billing {key}. Use up to {limit} characters.")
        if value:
            result[key] = value
    result["country"] = result["country"].upper()
    if not re.fullmatch(r"[A-Z]{2}", result["country"]):
        raise ValueError("Enter a two-letter billing country code.")
    postal_pattern = r"[0-9]{5}(?:[0-9]{4})?" if result["country"] == "US" else r"[A-Za-z0-9]{1,9}"
    if not re.fullmatch(postal_pattern, result["postal"]):
        raise ValueError("Enter a valid billing postal code.")
    return result


class CardPointe:
    def __init__(self, site, merchant_id, username, password, *, timeout=40):
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,63}", site):
            raise ValueError("Use the Fiserv-assigned site identifier, not a URL.")
        if not re.fullmatch(r"[0-9]{1,32}", merchant_id):
            raise ValueError("Invalid merchant ID.")
        if not username or not password or ":" in username:
            raise ValueError("Invalid gateway credentials.")
        self.base = f"https://{site}.cardconnect.com/cardconnect/rest/"
        self.merchant_id = merchant_id
        self._authorization = "Basic " + base64.b64encode(
            f"{username}:{password}".encode()).decode("ascii")
        self.timeout = timeout
        self._opener = build_opener(NoRedirect())

    @staticmethod
    def amount(cents):
        if type(cents) is not int or cents <= 0:
            raise ValueError("Amount must be positive integer cents.")
        return format(Decimal(cents) / 100, ".2f")

    @staticmethod
    def segment(value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ValueError("Invalid gateway reference.")
        return quote(value, safe="")

    def _request(self, endpoint, payload=None, *, method="PUT"):
        body = None if payload is None else json.dumps(
            {**payload, "merchid": self.merchant_id}).encode()
        req = Request(self.base + endpoint, data=body, method=method,
                      headers={"Authorization": self._authorization,
                               "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                raw = response.read(1048577)
            if len(raw) > 1048576:
                raise ValueError("Oversized response")
            if endpoint.startswith("settlestat?") and raw.strip() in (b'"Null Batches"', b"Null Batches"):
                return []
            result = json.loads(raw)
            if not isinstance(result, (dict, list)):
                raise ValueError("Invalid response")
            return result
        except (URLError, OSError, ValueError) as exc:
            reason = "Gateway connection failed."
            if isinstance(exc, HTTPError):
                reason = f"Gateway returned HTTP {exc.code}."
            elif isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
                reason = "Gateway request timed out."
            elif isinstance(exc, ValueError):
                reason = "Gateway returned unreadable or oversized data."
            failure = GatewayUncertain("Gateway outcome unverified; inquire before retrying.")
            failure.diagnostic = reason
            raise failure from None

    def test_connection(self):
        req = Request(self.base, data=json.dumps({'merchid': self.merchant_id}).encode(),
                      method='PUT', headers={'Authorization': self._authorization,
                      'Content-Type': 'application/json'})
        try:
            with self._opener.open(req, timeout=self.timeout) as response:
                raw = response.read(4097)
            plain = rb'CardConnect REST Servlet\.?'
            html = rb'<html lang="en">\s*<body>\s*<h1>\s*CardConnect REST Servlet\.?\s*</h1>\s*</body>\s*</html>'
            if len(raw) > 4096 or not (re.fullmatch(plain, raw.strip()) or re.fullmatch(html, raw.strip())):
                raise ValueError('Unexpected connection response')
        except (URLError, OSError, ValueError) as exc:
            cause = exc.reason if isinstance(exc, URLError) else exc
            diagnostic = 'Could not connect to CardPointe. Check the API server and network connection.'
            if isinstance(exc, HTTPError):
                if exc.code == 401:
                    diagnostic = ('CardPointe did not accept the API credentials (HTTP 401). '
                                  'Check the selected environment, API username, password and merchant ID.')
                elif exc.code in (301, 302, 303, 307, 308):
                    diagnostic = 'CardPointe returned a redirect. Check the assigned HTTPS API server.'
                else:
                    diagnostic = f'CardPointe connection test returned HTTP {exc.code}. Check the API server or try again later.'
            elif isinstance(cause, ssl.SSLCertVerificationError):
                diagnostic = 'Could not verify the CardPointe server certificate. Check the API server and trusted certificates.'
            elif isinstance(cause, TimeoutError):
                diagnostic = 'CardPointe connection test timed out. Check the network connection and try again.'
            elif isinstance(cause, socket.gaierror):
                diagnostic = 'Could not resolve the CardPointe API server. Check the gateway site and server DNS.'
            elif isinstance(cause, ssl.SSLError):
                diagnostic = 'Could not establish a secure connection to CardPointe. Check the API server and network connection.'
            elif isinstance(exc, ValueError):
                diagnostic = 'CardPointe returned an unexpected or oversized connection response. Check the assigned API server.'
            failure = GatewayUncertain('Unable to validate gateway credentials.')
            failure.diagnostic = diagnostic
            raise failure from None
        return True

    def authorize(self, *, token, cents, order_id, capture=True, expiry=None, receipt=False, ecommerce=False, billing=None):
        # Accept tokenized account input only; CardSecure tokens begin with 9.
        if not isinstance(token, str) or not re.fullmatch(r"9[0-9]{15}", token):
            raise ValueError("A CardSecure token is required.")
        self.segment(order_id)
        if type(capture) is not bool:
            raise ValueError("Invalid capture flag.")
        if type(receipt) is not bool:
            raise ValueError("Invalid receipt request.")
        if type(ecommerce) is not bool:
            raise ValueError("Invalid payment origin.")
        payload = {"account": token, "amount": self.amount(cents),
                   "orderid": order_id, "capture": "Y" if capture else "N"}
        if ecommerce:
            payload["ecomind"] = "E"
        if billing is not None:
            if not ecommerce:
                raise ValueError("Billing verification requires an ecommerce payment.")
            payload.update(validate_billing(billing))
        if expiry is not None:
            if not isinstance(expiry, str) or not re.fullmatch(r"(0[1-9]|1[0-2])[0-9]{2}", expiry):
                raise ValueError("Invalid card expiration.")
            payload["expiry"] = expiry
        if receipt:
            payload["receipt"] = "y"
        return self._request("auth", payload)

    def inquire(self, retref):
        return self._request("inquire/" + self.segment(retref) + "/" + self.merchant_id,
                             method="GET")

    def inquire_order(self, order_id):
        return self._request("inquireByOrderid/" + self.segment(order_id) + "/" + self.merchant_id,
                             method="GET")

    def capture(self, retref, cents):
        return self._request("capture", {"retref": self.segment(retref), "amount": self.amount(cents)})

    def void(self, retref):
        return self._request("void", {"retref": self.segment(retref)})

    def refund(self, retref, cents, *, order_id=None):
        payload={"retref":self.segment(retref),"amount":self.amount(cents)}
        if order_id is not None:
            payload.update(orderid=self.segment(order_id),receipt="y")
        return self._request("refund",payload)

    def settlement_batch(self, batch_id):
        if not isinstance(batch_id,str) or not re.fullmatch(r"[0-9]{1,12}",batch_id):
            raise ValueError("Enter a valid numeric settlement batch ID.")
        query=urlencode({"merchid":self.merchant_id,"batchid":batch_id})
        return self._request("settlestat?"+query,method="GET")


    def funding(self, funding_date, *, page=1, limit=100):
        from datetime import date
        if not isinstance(funding_date,str):
            raise ValueError("Enter a funding date.")
        day=date.fromisoformat(funding_date)
        if day.isoformat()!=funding_date or type(page) is not int or not 1<=page<=1000 or type(limit) is not int or not 1<=limit<=100:
            raise ValueError("Invalid funding date or page.")
        query=urlencode({"merchid":self.merchant_id,"date":day.strftime("%Y%m%d"),
            "page":page,"limit":limit,"paymenttype":"card"})
        return self._request("funding?"+query,method="GET")
