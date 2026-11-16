"""Resolve street-address suggestions without exposing the Places key to browsers."""

from http.client import HTTPSConnection, HTTPException
import json
import re
from urllib.parse import quote, urlencode


class PlacesError(Exception):
    pass


def session_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,36}", value):
        raise ValueError("Start a new address search.")
    return value


def places(method, path, field_mask, payload=None, *, key):
    if not key:
        raise PlacesError("Google Places address suggestions are unavailable.")
    connection = HTTPSConnection("places.googleapis.com", timeout=4)
    try:
        connection.request(method, path, body=json.dumps(payload) if payload is not None else None, headers={
            "Content-Type": "application/json", "X-Goog-Api-Key": key, "X-Goog-FieldMask": field_mask})
        response = connection.getresponse()
        if response.status != 200:
            raise PlacesError("Address suggestions are unavailable. You can enter the address manually.")
        return json.loads(response.read(65536))
    except (OSError, HTTPException, ValueError) as exc:
        raise PlacesError("Address suggestions are unavailable. You can enter the address manually.") from exc
    finally:
        connection.close()


def suggest(body, key):
    text, session = body.get("input"), session_token(body.get("session"))
    if not isinstance(text, str) or not 3 <= len(text.strip()) <= 200:
        raise ValueError("Enter at least three address characters.")
    result = places("POST", "/v1/places:autocomplete", "suggestions.placePrediction.placeId,suggestions.placePrediction.text",
                    {"input": text.strip(), "sessionToken": session,
                     "includedPrimaryTypes": ["street_address", "premise", "subpremise"]}, key=key)
    return [{"id": item["placeId"], "label": item["text"]["text"]}
            for row in result.get("suggestions", [])[:5] if (item := row.get("placePrediction"))
            and item.get("placeId") and item.get("text", {}).get("text")]


def resolve(body, key):
    place, session = body.get("id"), session_token(body.get("session"))
    if not isinstance(place, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,250}", place):
        raise ValueError("Choose an address suggestion again.")
    path = "/v1/places/" + quote(place, safe="") + "?" + urlencode({"sessionToken": session})
    result = places("GET", path, "addressComponents,attributions", key=key)
    parts = {kind: item for item in result.get("addressComponents", []) for kind in item.get("types", [])}

    def part(kind, key="longText"):
        return parts.get(kind, {}).get(key, "")

    street = " ".join(filter(None, (part("street_number"), part("route"))))
    if not street:
        raise ValueError("This suggestion has no street address. Enter the street manually.")
    postal = "-".join(filter(None, (part("postal_code"), part("postal_code_suffix"))))
    return {"street": street, "unit": part("subpremise"),
            "city": part("locality") or part("postal_town") or part("sublocality_level_1"),
            "state": part("administrative_area_level_1", "shortText"), "postal": postal,
            "country": part("country", "shortText"),
            "attributions": [{"provider": item["provider"], "url": item.get("providerUri", "")}
                             for item in result.get("attributions", []) if item.get("provider")]}
