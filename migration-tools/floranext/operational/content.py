"""Optional private storefront draft and proposal details from a normalized bundle."""

import base64
import hashlib
import json
import sys
from pathlib import Path

from . import ownership as own
from .core import money_minor, require, table_exists


def runtime():
    root = str(Path(__file__).resolve().parents[3])
    if root not in sys.path:
        sys.path.insert(0, root)
    from app import proposal_images, storefront

    return storefront, proposal_images


def asset(root, relative):
    path = (root / relative).resolve()
    require(path.is_relative_to(root) and path.is_file(), "Missing or unsafe local image path.")
    require(path.stat().st_size <= 5 * 1024 * 1024, "Image exceeds 5 MB.")
    raw = path.read_bytes()
    return {"path": relative, "sha256": hashlib.sha256(raw).hexdigest()}


def clean(root, item):
    require(asset(root, item["path"]) == item, "Image changed after planning.")
    data = (root / item["path"]).read_bytes()
    return runtime()[1].clean_image(base64.b64encode(data).decode("ascii"))


def prepare(root, data, catalog):
    root = Path(root).resolve()
    for proposal in data["proposals"]:
        for image in proposal["raw"].get("images", []):
            image["asset"] = asset(root, image["file"])
    path = root / "storefront-draft.json"
    if not catalog or not path.exists():
        return
    draft = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(draft, dict) and bool(draft), "Expected a complete storefront draft.")
    require(
        set(draft)
        <= {"shop", "products", "collections", "pages", "locations", "areas", "addon_groups", "redirects"},
        "Unknown storefront section.",
    )
    products = {r["sku"]: r for r in data["catalog"]}
    for product in draft.get("products", []):
        row = products.get(product.get("sku"))
        require(row, "Storefront SKU missing from catalog input.")
        product["fn_id"] = row.get("fn_id") or ""
        if row.get("description"):
            product.setdefault("description", row["description"])
        if row.get("disabled"):
            product["listed"] = False
    files = {}
    for node in nodes(draft):
        for key in ("photo_file", "logo_file"):
            if node.get(key):
                files[node[key]] = asset(root, node[key])
    data["storefront"] = [{"draft": draft, "files": files}]


def nodes(value):
    if isinstance(value, dict):
        yield value
        for child in list(value.values()):
            yield from nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from nodes(child)


def write_draft(db, record, root):
    sf, _ = runtime()
    db.execute(sf.STATE_SCHEMA)
    db.execute(sf.PHOTO_SCHEMA)
    draft = json.loads(json.dumps(record["draft"]))
    for node in nodes(draft):
        for key in ("photo_file", "logo_file"):
            if not node.get(key):
                continue
            mime, blob = clean(root, record["files"][node.pop(key)])
            name = hashlib.sha256(blob).hexdigest()[:32] + "." + sf.EXTENSIONS[mime]
            db.execute(
                "INSERT OR IGNORE INTO storefront_photos VALUES(?,?,?,datetime('now'))", (name, mime, blob)
            )
            require(
                db.execute("SELECT data FROM storefront_photos WHERE name=?", (name,)).fetchone()[0] == blob,
                "Photo identity collision.",
            )
            node[key.removesuffix("_file")] = name
    require(
        db.execute("SELECT coalesce(sum(length(data)),0) FROM storefront_photos").fetchone()[0]
        <= sf.MAX_PHOTOS,
        "Storefront photo limit exceeded.",
    )
    normalized = sf.normalize(db, draft)
    for product in normalized["products"]:
        row = sf.catalog_product(db, product)
        require(row and row["sku"] == product["sku"], "Storefront product mapping mismatch.")
    payload = sf.serialized(normalized)
    require(len(payload.encode()) <= sf.MAX_DOCUMENT, "Draft too large.")
    db.execute(
        """INSERT INTO storefront(id,revision,draft) VALUES(1,1,?)
        ON CONFLICT(id) DO UPDATE SET revision=revision+1,draft=excluded.draft""",
        (payload,),
    )


def draft_snapshot(db):
    if not table_exists(db, "storefront"):
        return []
    row = db.execute("SELECT revision,draft FROM storefront WHERE id=1").fetchone()
    if not row:
        return []
    result = list(row)
    for name in sorted(runtime()[0].photo_names(json.loads(row[1]))):
        photo = db.execute("SELECT mime,data FROM storefront_photos WHERE name=?", (name,)).fetchone()
        result.append([name, photo[0], hashlib.sha256(photo[1]).hexdigest()] if photo else None)
    return result


def proposal_snapshot(db, pid):
    result = own.rows(db, "proposals", "entity_id=?", pid)
    for table in ("proposal_sections", "proposal_items", "proposal_images", "proposal_payments"):
        if table_exists(db, table):
            result.extend(own.rows(db, table, "proposal_id=?", pid))
    return result


def proposal_details(db, record, root):
    raw = record["raw"]
    pid = record["entity_id"]
    for key, table in (
        ("sections", "proposal_sections"),
        ("images", "proposal_images"),
        ("payments", "proposal_payments"),
    ):
        if key not in raw:
            continue
        require(
            table_exists(db, table), "Initialize the matching POS schema before importing proposal details."
        )
        existing = db.execute(f"SELECT 1 FROM {table} WHERE proposal_id=?", (pid,)).fetchone()
        require(not existing, "Changed proposal children require review to preserve their local IDs.")
    require(not raw.get("items"), "Group proposal items under sections.")
    for index, section in enumerate(raw.get("sections", [])):
        sid = db.execute(
            "INSERT INTO proposal_sections(proposal_id,name,sort,source) VALUES(?,?,?,'floranext')",
            (pid, section["name"], index),
        ).lastrowid
        for position, item in enumerate(section.get("items", [])):
            db.execute(
                """INSERT INTO proposal_items(proposal_id,section_id,name,qty,price,row_total,
                       description,sort,source) VALUES(?,?,?,?,?,?,?,?,'floranext')""",
                (
                    pid,
                    sid,
                    item["name"],
                    item["qty"],
                    money_minor(str(item["price"]), 2) / 100,
                    money_minor(str(item["row_total"]), 2) / 100,
                    item.get("description"),
                    position,
                ),
            )
    if raw.get("images"):
        _, images = runtime()
        require(len(raw["images"]) <= images.MAX_IMAGES, "Too many proposal images.")
        for image in raw["images"]:
            mime, blob = clean(root, image["asset"])
            db.execute(
                """INSERT INTO proposal_images(proposal_id,title,caption,include_in_contract,
                       content_type,image) VALUES(?,?,?,?,?,?)""",
                (pid, *images.image_metadata(image), mime, blob),
            )
    for payment in raw.get("payments", []):
        db.execute(
            """INSERT INTO proposal_payments(proposal_id,amount,method,paid_on,notes,source,kind,
                   applied_to_total) VALUES(?,?,?,?,?,'floranext',?,?)""",
            (
                pid,
                money_minor(str(payment["amount"]), 2) / 100,
                payment["method"],
                payment["paid_on"],
                payment.get("notes"),
                payment.get("kind", "payment"),
                payment.get("applied_to_total", 1),
            ),
        )
