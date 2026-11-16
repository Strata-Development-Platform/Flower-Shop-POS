"""Private, per-proposal reference images stored with the proposal backup."""

import base64
import binascii
from contextlib import closing
from io import BytesIO

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import proposal_contracts
    from .request_payloads import json_object
else:
    import proposal_contracts
    from request_payloads import json_object


MAX_IMAGES = 20
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_BYTES = 7 * 1024 * 1024


def migrate(con):
    con.execute("""CREATE TABLE IF NOT EXISTS proposal_images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        proposal_id INTEGER NOT NULL REFERENCES proposals(entity_id) ON DELETE CASCADE,
        title TEXT NOT NULL,
        caption TEXT NOT NULL,
        include_in_contract INTEGER NOT NULL CHECK(include_in_contract IN (0,1)),
        content_type TEXT NOT NULL,
        image BLOB NOT NULL
    )""")
    con.execute("CREATE INDEX IF NOT EXISTS proposal_images_proposal ON proposal_images(proposal_id, id)")


def list_images(con, pid, *, client=False):
    visibility = " AND include_in_contract=1" if client else ""
    return [dict(row) for row in con.execute(
        "SELECT id, title, caption, include_in_contract FROM proposal_images WHERE proposal_id=?"
        + visibility + " ORDER BY id", (pid,))]


def image_metadata(body):
    title = proposal_contracts.text(body.get("title"), "Image title", 160, required=True)
    caption = proposal_contracts.text(body.get("caption"), "Image caption", 1000)
    include = body.get("include_in_contract", False)
    if type(include) is not bool:
        raise ValueError("Choose whether to include the image in the client PDF.")
    return title, caption, include


def clean_image(encoded):
    if not isinstance(encoded, str) or len(encoded) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
        raise ValueError("Choose a JPEG, PNG, or WebP image up to 5 MB.")
    try:
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 24_000_000 or getattr(source, "is_animated", False):
                raise ValueError
            image_format = source.format
            mode = "RGBA" if image_format != "JPEG" and ("A" in source.getbands() or "transparency" in source.info) else "RGB"
            image = ImageOps.exif_transpose(source).convert(mode)
            image.thumbnail((2800, 2800))
            image.info.clear()
            output = BytesIO()
            image.save(output, image_format, quality=88, optimize=True)
    except (ValueError, binascii.Error, OSError, Image.DecompressionBombError, SyntaxError):
        raise ValueError("Choose a valid still JPEG, PNG, or WebP image up to 24 megapixels and 5 MB.") from None
    if output.tell() > MAX_IMAGE_BYTES:
        raise ValueError("The processed image is larger than 5 MB. Resize it and try again.")
    return Image.MIME[image_format], output.getvalue()


def attach(pos, pid, body):
    try:
        metadata = image_metadata(body)
        media_type, image = clean_image(body.get("image"))
    except ValueError as error:
        return JSONResponse({"error": str(error)}, 400)
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if not con.execute("SELECT 1 FROM proposals WHERE entity_id=?", (pid,)).fetchone():
            return JSONResponse({"error": "Proposal not found."}, 404)
        count = con.execute("SELECT count(*) FROM proposal_images WHERE proposal_id=?", (pid,)).fetchone()[0]
        if count >= MAX_IMAGES:
            return JSONResponse({"error": f"A proposal can hold up to {MAX_IMAGES} images."}, 409)
        cur = con.execute("""INSERT INTO proposal_images(proposal_id,title,caption,include_in_contract,content_type,image)
            VALUES(?,?,?,?,?,?)""", (pid, *metadata, media_type, image))
        pos.audit(con, "proposals", pid, "image_added", None, str(cur.lastrowid))
        return {"ok": True, "id": cur.lastrowid}


def change(pos, pid, iid, body):
    with closing(pos.get_rw()) as con, con:
        con.execute("BEGIN IMMEDIATE")
        if body is None:
            cur = con.execute("DELETE FROM proposal_images WHERE proposal_id=? AND id=?", (pid, iid))
            action = "image_removed"
        else:
            try:
                metadata = image_metadata(body)
            except ValueError as error:
                return JSONResponse({"error": str(error)}, 400)
            cur = con.execute("""UPDATE proposal_images SET title=?,caption=?,include_in_contract=?
                WHERE proposal_id=? AND id=?""", (*metadata, pid, iid))
            action = "image_updated"
        if not cur.rowcount:
            return JSONResponse({"error": "Proposal image not found."}, 404)
        pos.audit(con, "proposals", pid, action, None, str(iid))
    return {"ok": True}


def bind_routes(app, pos):
    @app.post("/api/proposal/{pid}/images")
    async def proposal_image_add(pid: int, request: Request):
        denied = await pos.guard(request)
        if denied:
            return denied
        return await run_in_threadpool(attach, pos, pid, await json_object(request, MAX_UPLOAD_BYTES))

    @app.get("/api/proposal/{pid}/images/{iid}")
    async def proposal_image_file(pid: int, iid: int, request: Request):
        denied = await pos.guard(request)
        if denied:
            return denied
        with closing(pos.get_db()) as con:
            row = con.execute("SELECT content_type,image FROM proposal_images WHERE proposal_id=? AND id=?",
                              (pid, iid)).fetchone()
        if row is None:
            return JSONResponse({"error": "Proposal image not found."}, 404)
        return Response(row["image"], media_type=row["content_type"], headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})

    @app.put("/api/proposal/{pid}/images/{iid}")
    async def proposal_image_update(pid: int, iid: int, request: Request):
        denied = await pos.guard(request)
        if denied:
            return denied
        return await run_in_threadpool(change, pos, pid, iid, await json_object(request))

    @app.delete("/api/proposal/{pid}/images/{iid}")
    async def proposal_image_remove(pid: int, iid: int, request: Request):
        denied = await pos.guard(request)
        if denied:
            return denied
        return await run_in_threadpool(change, pos, pid, iid, None)
