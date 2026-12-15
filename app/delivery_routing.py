"""Driving mileage quotes and delivery-area validation for order entry."""

from decimal import Decimal, DecimalException, ROUND_CEILING, ROUND_HALF_UP
import hashlib
import hmac
from http.client import HTTPSConnection, HTTPException
import json
import math
import re
import time
from urllib.parse import urlencode

if __package__:
    from . import order_pricing
else:
    import order_pricing


SETTINGS = {
    "delivery_zip_enabled": ("0", "Set delivery prices by ZIP code", "bool"),
    "delivery_zip_prices": ("", "ZIP delivery prices", "text"),
    "delivery_distance_enabled": ("0", "Use driving distance for delivery charges", "bool"),
    "delivery_default": ("10.00", "Standard delivery charge ($)", "money"),
    "delivery_mileage_basis": ("one_way", "Delivery mileage to charge for", "text"),
    "delivery_local_miles": ("5.00", "Miles included in the standard charge", "money"),
    "delivery_extra_mile_fee": ("0.00", "Charge per extra mile ($)", "money"),
    "delivery_cutoff_miles": ("25.00", "Delivery cutoff (one-way miles)", "money"),
}
METERS_PER_MILE = Decimal("1609.344")
QUOTE_TTL = 900
NO_ROUTE = (-1, -1)


def reported_miles(value):
    if value is None or value == "":
        return None
    if type(value) in (int, float, str):
        text = str(value).strip()
        if re.fullmatch(r"(?:[0-9]+(?:\.[0-9]{1,2})?|\.[0-9]{1,2})", text):
            miles = float(text)
            if math.isfinite(miles):
                return miles
    raise ValueError("Enter actual miles as a non-negative number with up to two decimal places.")


def zip_enabled(settings):
    return str(settings.get("delivery_zip_enabled", "0")).strip().lower() in order_pricing.TRUE_VALUES


def zip_prices(value):
    if not isinstance(value, str) or len(value) > 16000:
        raise ValueError("Enter a ZIP price list of up to 16,000 characters.")
    rates = {}
    for line in value.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9]{5})\s+([0-9]{1,6}(?:\.[0-9]{1,2})?|\.[0-9]{1,2})", line.strip())
        if not match:
            raise ValueError("Each row needs a five-digit ZIP code and a nonnegative price, such as 12.50.")
        postal, price = match.groups()
        if postal in rates:
            raise ValueError(f"ZIP {postal} appears twice. Keep one price per ZIP code.")
        rates[postal] = order_pricing.amount(price, "ZIP delivery price")
    return rates


def normalize_zip_prices(value):
    result = "\n".join(f"{postal} {price:.2f}" for postal, price in zip_prices(value).items())
    if len(result) > 16000:
        raise ValueError("The ZIP price list is too long.")
    return result


def prices_for(settings, destination):
    prices = preferences(settings)
    if zip_enabled(settings):
        match = re.search(r"(?:^|[\s,])([0-9]{5})(?:-[0-9]{4})?(?:[\s,]+(?:U\.?S\.?(?:A\.?)?|United States(?: of America)?))?[\s,.]*$",
                          destination, re.I)
        if match:
            postal = match.group(1)
            rate = zip_prices(settings.get("delivery_zip_prices", "")).get(postal)
            if rate is not None:
                # Bind only the applicable rate to the signed quote.
                prices.update(price_zip=postal, zip_charge=rate)
    return prices


def enabled(settings):
    return zip_enabled(settings) or str(settings.get("delivery_distance_enabled", "0")).strip().lower() in order_pricing.TRUE_VALUES


def preferences(settings):
    basis = settings.get("delivery_mileage_basis", SETTINGS["delivery_mileage_basis"][0])
    if basis not in ("one_way", "round_trip"):
        raise ValueError("Choose one-way or round-trip delivery pricing.")
    try:
        prices = {key: order_pricing.amount(settings.get(key, default), label)
                  for key, (default, label, kind) in SETTINGS.items() if kind == "money"}
    except DecimalException:
        raise ValueError("Delivery settings exceed the supported precision.") from None
    cutoff = prices["delivery_cutoff_miles"]
    if cutoff <= 0:
        raise ValueError("The delivery cutoff must be positive.")
    if basis == "one_way" and cutoff < prices["delivery_local_miles"]:
        raise ValueError("For one-way pricing, the delivery cutoff must be at least the included mileage.")
    return {**prices, "delivery_mileage_basis": basis}


def address(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise ValueError("Enter a complete delivery address.")
    return ", ".join(line.strip() for line in value.splitlines() if line.strip())


def quote_addresses(value, fields=None):
    """Keep the quote bound to the full address, but geocode only postal fields."""
    full = address(value)
    if fields is None:
        return full, full
    if not isinstance(fields, dict):
        raise ValueError("Send valid delivery address fields.")
    parts = {}
    for key in ("company", "street", "unit", "city", "state", "postal", "country"):
        text = fields.get(key, "")
        if not isinstance(text, str) or len(text) > 500 or any(ord(char) < 32 for char in text):
            raise ValueError("Send valid delivery address fields.")
        parts[key] = text.strip()
    locality = " ".join(filter(None, (", ".join(filter(None, (parts["city"], parts["state"]))), parts["postal"])))
    formatted = "\n".join(filter(None, (parts["company"], parts["street"], parts["unit"], locality, parts["country"])))
    if not parts["street"] or not parts["city"] or address(formatted) != full:
        raise ValueError("The delivery address changed. Calculate the delivery route again.")
    destination = address("\n".join(filter(None, (parts["street"], locality, parts["country"]))))
    return full, destination


def shop_address(settings):
    street, locality = (str(settings.get(key) or "").strip() for key in ("shop_addr1", "shop_addr2"))
    if not street or not locality:
        raise ValueError("Set the shop street address and city, state and ZIP under Shop branding.")
    return address(f"{street}\n{locality}")


def directions_url(origin, destination):
    try:
        origin, destination = address(origin), address(destination)
    except ValueError:
        return None
    return "https://www.google.com/maps/dir/?" + urlencode({
        "api": "1", "origin": origin, "destination": destination, "travelmode": "driving",
    })


def is_delivery(body):
    order_type = str(body.get("order_type") or "Phone / Delivery").lower()
    suffix = str(body.get("channel_suffix") or "").strip().lower().split("-")[0]
    if suffix in {"pu", "wire out"} or re.search(r"\b(pick[\s-]*up|wire[\s-]*out|taken)\b", order_type):
        return False
    return ("delivery" in order_type or "standing order" in order_type
            or bool(str(body.get("shipping_address") or "").strip()))


class RouteError(Exception):
    pass


def driving_distances(api_key, origin, destination):
    if not api_key:
        raise RouteError("Driving route lookup needs a Google Routes API key on the POS host.")
    connection = HTTPSConnection("routes.googleapis.com", timeout=5)
    try:
        connection.request("POST", "/directions/v2:computeRoutes", body=json.dumps({
            "origin": {"address": origin}, "intermediates": [{"address": destination}],
            "destination": {"address": origin}, "travelMode": "DRIVE", "routingPreference": "TRAFFIC_UNAWARE",
        }), headers={"Content-Type": "application/json", "X-Goog-Api-Key": api_key,
                     "X-Goog-FieldMask": "routes.legs.distanceMeters,geocodingResults"})
        response = connection.getresponse()
        if response.status != 200:
            raise RouteError("Route lookup failed. Check the address and the shop's Routes API configuration.")
        result = json.loads(response.read(65536))
        geocodes = result.get("geocodingResults", {})
        if any(geocode.get("partialMatch") for geocode in
               (geocodes.get("origin", {}), geocodes.get("destination", {}))):
            raise RouteError("Google Maps matched only part of the shop address. Check it under Shop branding.")
        if any(geocode.get("partialMatch") for geocode in geocodes.get("intermediates", [])):
            raise RouteError("Google Maps matched only part of the delivery address. Check the street, city and ZIP.")
        legs = result["routes"][0]["legs"]
        distances = tuple(leg.get("distanceMeters", 0) for leg in legs)
        if len(distances) != 2 or any(type(value) is not int or value < 0 for value in distances):
            raise ValueError
        return distances
    except (OSError, HTTPException, ValueError, TypeError, IndexError, KeyError, AttributeError) as exc:
        raise RouteError("A driving route could not be verified. Check the delivery address.") from exc
    finally:
        connection.close()


def miles(meters):
    return Decimal(meters) / METERS_PER_MILE


def estimate(prices, outbound, inbound):
    cutoff = prices["delivery_cutoff_miles"]
    basis = prices["delivery_mileage_basis"]
    quote = {**mileage_estimate(outbound, inbound), "mileage_basis": basis, "cutoff_miles": float(cutoff)}
    if "zip_charge" in prices:
        return {**quote, "price_zip": prices["price_zip"], "charge": float(prices["zip_charge"]),
                "requires_override": (outbound, inbound) == NO_ROUTE or miles(outbound) > cutoff}
    if (outbound, inbound) == NO_ROUTE:
        return {**quote, "requires_override": True}
    billable_miles = miles(outbound + inbound if basis == "round_trip" else outbound)
    extra_miles = max(Decimal(0), billable_miles - prices["delivery_local_miles"]).to_integral_value(rounding=ROUND_CEILING)
    charge = prices["delivery_default"] + extra_miles * prices["delivery_extra_mile_fee"]
    return {**quote, "charge": float(charge), "requires_override": miles(outbound) > cutoff}


def quote_signature(secret, data, origin, destination, prices, location=None):
    # Keep active one-way quotes valid across an upgrade and bind round-trip quotes to their pricing basis.
    terms = {key: str(value) for key, value in prices.items()
             if key != "delivery_mileage_basis" or value != "one_way"}
    message = json.dumps([data, origin, destination, location, terms], sort_keys=True)
    return hmac.new(secret, ("delivery-v1:" + message).encode(), hashlib.sha256).hexdigest()


def make_quote(secret, prices, origin, destination, distances, *, location=None):
    expires = int(time.time()) + QUOTE_TTL
    data = f"{expires}:{distances[0]}:{distances[1]}"
    return f"{data}:{quote_signature(secret, data, origin, destination, prices, location)}"


def checkout_quote(body, settings, secret, *, location=None, allow_estimate=False, paid_review=False):
    token = body.get("delivery_route_quote")
    pricing_enabled = enabled(settings) or bool(paid_review and token)
    if not is_delivery(body) or (not pricing_enabled and not (allow_estimate and token)):
        return None
    try:
        origin, destination = shop_address(settings), address(body.get("shipping_address"))
    except ValueError:
        if pricing_enabled:
            raise
        return None
    try:
        if paid_review:
            # Rebuild the signed terms from the paid checkout. Later ZIP edits
            # must not reprice a payment waiting for staff acceptance.
            prices = preferences(settings)
            if body.get("paid_delivery_zip"):
                prices.update(price_zip=body["paid_delivery_zip"],
                              zip_charge=order_pricing.amount(body["delivery_charge"], "Paid delivery"))
        else:
            prices = prices_for(settings, destination) if pricing_enabled else {}
        expires, outbound, inbound, digest = token.split(":", 3)
        if len(token) > 120 or (not paid_review and int(expires) <= int(time.time())):
            raise ValueError
        data = f"{expires}:{outbound}:{inbound}"
        if not hmac.compare_digest(digest, quote_signature(secret, data, origin, destination, prices, location)):
            raise ValueError
        outbound, inbound = int(outbound), int(inbound)
    except (ValueError, AttributeError, TypeError):
        if not pricing_enabled:
            return None
        raise ValueError("Calculate the delivery route again before saving this order.") from None
    if not pricing_enabled:
        return mileage_estimate(outbound, inbound)
    result = estimate(prices, outbound, inbound)
    if result["requires_override"] and body.get("delivery_route_override") is not True:
        raise ValueError("Review and confirm the delivery warning before saving.")
    result["override_reason"] = ("Driving route unavailable" if (outbound, inbound) == NO_ROUTE else "Outside delivery area")
    return result


def mileage_estimate(outbound, inbound):
    if (outbound, inbound) == NO_ROUTE:
        return {"one_way_miles": None, "round_trip_miles": None, "charge": None, "requires_override": False}
    return {"one_way_miles": float(miles(outbound).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "round_trip_miles": float(miles(outbound + inbound).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
            "charge": None, "requires_override": False}

# This opt-in policy is deliberately independent of the POS delivery cutoff.
STOREFRONT_WIRE_SETTINGS = {
    "storefront_wire_enabled": ("0", "Enable storefront Wire-Out policy", "bool"),
    "storefront_wire_max_miles": ("25.00", "Maximum local storefront delivery (one-way miles)", "money"),
    "storefront_wire_delivery_fee": ("15.00", "Storefront Wire-Out delivery charge ($)", "money"),
    "storefront_wire_service_fee": ("0.00", "Storefront Wire-Out service charge ($)", "money"),
}


def storefront_wire_enabled(settings):
    return order_pricing.checkbox(settings.get("storefront_wire_enabled", "0")) == "1"


def storefront_wire_preferences(settings):
    result = {"storefront_wire_enabled": order_pricing.checkbox(settings.get("storefront_wire_enabled", "0"))}
    try:
        for key, (default, label, kind) in STOREFRONT_WIRE_SETTINGS.items():
            if kind == "money":
                result[key] = order_pricing.amount(settings.get(key, default), label)
    except DecimalException:
        raise ValueError("Storefront Wire-Out settings exceed supported precision.") from None
    if not 0 < result["storefront_wire_max_miles"] <= 10000:
        raise ValueError("Enter a storefront delivery limit greater than zero and no more than 10,000 miles.")
    if any(result[k] > 2500 for k in ("storefront_wire_delivery_fee", "storefront_wire_service_fee")):
        raise ValueError("Storefront Wire-Out fees must not exceed $2,500 each.")
    return result


def storefront_wire_terms(settings, destination):
    terms = prices_for(settings, destination)
    terms.update(storefront_wire_preferences(settings))
    terms["storefront_local_pricing"] = "1" if enabled(settings) else "0"
    return terms


def storefront_wire_quote(body, settings, secret, *, location):
    """Verify the address-bound route and apply the separate storefront policy."""
    origin = shop_address(settings)
    destination = address(body.get("shipping_address"))
    terms = storefront_wire_terms(settings, destination)
    try:
        token = body["delivery_route_quote"]
        expires, outbound, inbound, digest = token.split(":", 3)
        data = f"{expires}:{outbound}:{inbound}"
        if len(token) > 120 or int(expires) <= int(time.time()) or not hmac.compare_digest(
                digest, quote_signature(secret, data, origin, destination, terms, location)):
            raise ValueError
        outbound, inbound = int(outbound), int(inbound)
        if min(outbound, inbound) < 0:
            raise ValueError
    except (ValueError, TypeError, AttributeError, KeyError):
        raise ValueError("Calculate the storefront delivery route again before paying.") from None
    remote = miles(outbound) > terms["storefront_wire_max_miles"]
    result = mileage_estimate(outbound, inbound)
    charge = (terms["storefront_wire_delivery_fee"] if remote else
              estimate(terms, outbound, inbound)["charge"] if enabled(settings) else terms["delivery_default"])
    return {"wire_out": remote, "one_way_miles": result["one_way_miles"],
            "round_trip_miles": result["round_trip_miles"],
            "cutoff_miles": float(terms["storefront_wire_max_miles"]),
            "delivery_charge": float(charge),
            "wire_fee": float(terms["storefront_wire_service_fee"]) if remote else 0.0}
