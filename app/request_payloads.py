"""Bounded request bodies."""

from contextlib import aclosing, asynccontextmanager
import json
from math import isfinite
from urllib.parse import parse_qsl

from fastapi import HTTPException
from starlette.formparsers import MultiPartException, MultiPartParser

STANDARD_JSON_LIMIT = 8 * 1024 * 1024


async def bounded_body(request, limit):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "The upload is too large.")
        body.extend(chunk)
    return body


def media_type(request):
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


@asynccontextmanager
async def bounded_multipart(request, limit, *, max_files, max_fields=0):
    if media_type(request) != "multipart/form-data":
        raise HTTPException(400, "Choose files to upload.")
    length = request.headers.get("content-length", "").lstrip("0")
    if length.isdecimal() and (len(length) > len(str(limit)) or int(length) > limit):
        raise HTTPException(413, "The upload is too large.")

    async def stream():
        size = 0
        async with aclosing(request.stream()) as body:
            async for chunk in body:
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "The upload is too large.")
                yield chunk

    try:
        async with aclosing(stream()) as chunks:
            form = await MultiPartParser(request.headers, chunks, max_files=max_files, max_fields=max_fields).parse()
    except MultiPartException as exc:
        raise HTTPException(400, exc.message) from exc
    try:
        yield form
    finally:
        await form.close()


def finite_number(value):
    number = float(value)
    if not isfinite(number):
        raise ValueError("Invalid JSON number.")
    return number


async def json_object(request, limit=8192, *, allow_empty=False):
    if not allow_empty and media_type(request) != "application/json":
        raise HTTPException(415, "Send JSON data.")
    body = await bounded_body(request, limit)
    if allow_empty and not body:
        return {}
    if media_type(request) != "application/json":
        raise HTTPException(415, "Send JSON data.")
    try:
        data = json.loads(body, parse_float=finite_number, parse_constant=finite_number)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Send valid JSON.") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "Send a JSON object.")
    return data


async def credential_form(request):
    body = await bounded_body(request, 16 * 1024)
    if not body:
        return {}
    if media_type(request) != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Submit the POS sign-in form.")
    try:
        return dict(parse_qsl(body.decode("utf-8"), keep_blank_values=True, max_num_fields=12, errors="strict"))
    except ValueError:
        raise HTTPException(400, "Submit a valid POS sign-in form.") from None
