"""Admin-only backup download, preview, and restore endpoints."""
import asyncio
import hashlib
import hmac
import os
from pathlib import Path
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import backup_restore, staff
else:
    import backup_restore
    import staff


INVALID_ARCHIVE = (ValueError, TypeError, KeyError, OverflowError, BadZipFile, EOFError, RuntimeError, CompressionError)
RESTORE_PATH = "/api/admin/backup/restore"


def error(message, status):
    return JSONResponse({"error": message}, status)


async def receive(request, destination):
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/zip":
        raise HTTPException(415, "Choose a Flower Shop POS backup ZIP.")
    size = 0
    digest = hashlib.sha256()
    async for chunk in request.stream():
        size += len(chunk)
        if size > backup_restore.MAX_UPLOAD:
            raise HTTPException(413, "Backup ZIPs can be up to 1 GiB.")
        digest.update(chunk)
        await run_in_threadpool(destination.write, chunk)
    await run_in_threadpool(destination.flush)
    return digest.hexdigest()


def install(pos):
    pending = 0
    restoring = False
    idle = asyncio.Event()
    idle.set()

    @pos.app.middleware("http")
    async def backup_maintenance(request, call_next):
        nonlocal pending
        if request.url.path.startswith("/static/") or request.url.path == RESTORE_PATH:
            return await call_next(request)
        if restoring:
            return error("A data restore is in progress. Try again shortly.", 503)
        pending += 1
        idle.clear()
        try:
            return await call_next(request)
        finally:
            pending -= 1
            if not pending:
                idle.set()

    @asynccontextmanager
    async def pause_requests():
        nonlocal restoring
        if restoring:
            raise HTTPException(409, "A data restore is already in progress.")
        restoring = True
        try:
            try:
                await asyncio.wait_for(idle.wait(), timeout=20)
            except TimeoutError as exc:
                raise HTTPException(409, "The POS is busy. Start the restore again when other requests finish.") from exc
            yield
        finally:
            restoring = False

    async def authorize(request):
        denied = await pos.guard(request)
        if denied is not None:
            return denied
        if pos.DEMO_MODE or not staff.CURRENT.get().admin:
            return error("Owner or administrator access is required.", 403)
        return None

    @pos.app.get("/api/admin/backup")
    async def backup_options(request: Request):
        if (denied := await authorize(request)) is not None:
            return denied
        return {"categories": [{"id": key, "label": label, "description": description}
                               for key, (label, description) in backup_restore.LABELS.items()]}

    @pos.app.get("/api/admin/backup/download")
    async def backup_download(request: Request):
        if (denied := await authorize(request)) is not None:
            return denied
        try:
            categories = backup_restore.select(request.query_params.getlist("category"))
        except backup_restore.BackupError as exc:
            return error(str(exc), 400)
        actor = staff.actor()

        def make_backup(path):
            css = Path(os.environ.get("POS_PRINT_CSS", str(pos.PRINTS / "archived-print.css")))
            with closing(pos.get_db()) as db:
                backup_restore.create(db, path, categories, Path(pos.GALLERY_FILES),
                                      pos.APP / "static" / "flowers", pos.PRINTS, css)
            with closing(pos.get_rw()) as db, db:
                pos.audit(db, "backup", "download", "categories", None, ", ".join(categories), actor=actor)

        path = None
        ready = False
        try:
            with NamedTemporaryFile(prefix="pos-backup-", suffix=".zip", delete=False) as temporary:
                path = Path(temporary.name)
            await run_in_threadpool(make_backup, path)
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d-%H%M%SZ")
            response = FileResponse(path, filename=f"flower-shop-pos-backup-{day}.zip", media_type="application/zip",
                                    background=BackgroundTask(path.unlink, missing_ok=True))
            ready = True
            return response
        except backup_restore.BackupError as exc:
            return error(str(exc), 409)
        except (OSError, sqlite3.Error, ValueError):
            pos.LOGGER.exception("Could not create the POS backup.")
            return error("The POS could not create the backup. Check available disk space and try again.", 500)
        finally:
            if path is not None and not ready:
                path.unlink(missing_ok=True)

    @pos.app.post("/api/admin/backup/preview")
    async def backup_preview(request: Request):
        if (denied := await authorize(request)) is not None:
            return denied

        def inspect(file):
            file.seek(0)
            with ZipFile(file) as archive:
                return backup_restore.preview(backup_restore.read_manifest(archive))

        try:
            with NamedTemporaryFile(prefix="pos-backup-preview-") as uploaded:
                digest = await receive(request, uploaded)
                result = await run_in_threadpool(inspect, uploaded)
            return {**result, "digest": digest}
        except backup_restore.BackupError as exc:
            return error(str(exc), 400)
        except INVALID_ARCHIVE:
            return error("The uploaded ZIP is damaged or uses an unsupported backup format.", 400)
        except OSError:
            return error("The POS could not read the uploaded backup. Check available disk space and try again.", 500)

    @pos.app.post(RESTORE_PATH)
    async def backup_apply(request: Request):
        if (denied := await authorize(request)) is not None:
            return denied
        if request.headers.get("x-pos-restore") != "replace":
            return error("Confirm replacement of the selected categories.", 400)
        actor = staff.actor()
        try:
            categories = backup_restore.select(request.query_params.getlist("category"))
        except backup_restore.BackupError as exc:
            return error(str(exc), 400)

        def apply(file):
            file.seek(0)
            with ZipFile(file) as archive, closing(pos.get_rw()) as db, db:
                manifest = backup_restore.read_manifest(archive)
                db.execute("BEGIN IMMEDIATE")
                # Verify the admin again after the upload and after taking the write lock.
                current = staff.session(db, request.cookies.get(pos.COOKIE))
                if not current or not current.admin or current.must_change_password:
                    raise HTTPException(403, "Sign in as an administrator and try again.")
                return backup_restore.restore(db, archive, manifest, categories, pos.audit, actor)

        try:
            with NamedTemporaryFile(prefix="pos-backup-restore-") as uploaded:
                digest = await receive(request, uploaded)
                reviewed = request.headers.get("x-pos-backup-digest", "")
                if not hmac.compare_digest(digest, reviewed):
                    return error("The ZIP changed since preview. Review the backup again.", 409)
                async with pause_requests():
                    email_needs_review = await run_in_threadpool(apply, uploaded)
        except backup_restore.BackupError as exc:
            return error(str(exc), 409)
        except sqlite3.IntegrityError:
            return error("The selected records violate a database rule. The restore was rolled back.", 409)
        except INVALID_ARCHIVE:
            return error("The uploaded ZIP is damaged or incompatible. The restore was rolled back.", 400)
        except (OSError, sqlite3.Error):
            pos.LOGGER.exception("Could not restore the POS backup.")
            return error("The POS could not restore the backup. Your previous data is still in place.", 500)
        return {"restored": list(categories), "sign_in": "records" in categories,
                "email_needs_review": email_needs_review}
