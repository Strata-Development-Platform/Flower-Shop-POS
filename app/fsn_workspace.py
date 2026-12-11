"""Flower Shop Network directory and POS wire order history."""
from contextlib import closing
import re

from fastapi import Request
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import fsn, fsn_orders, staff
    from .request_payloads import json_object
else:
    import fsn, fsn_orders, staff
    from request_payloads import json_object


FIND_FLORISTS = "RelayUtil.apiSearchFlorists"
PAGE_SIZE = 50


def florist_params(body):
    city, state, postal, amount = (body.get(key, "") for key in ("city", "state", "postal", "amount"))
    if any(not isinstance(value, str) for value in (city, state, postal, amount)):
        raise ValueError("Enter a city and state or a postal code.")
    city, state = city.strip(), state.strip().upper()
    postal = postal.strip().upper().replace(" ", "")
    if len(city) > 100 or (state and not re.fullmatch(r"[A-Z]{2}", state)):
        raise ValueError("Use a two-letter state or province code.")
    if postal and not re.fullmatch(r"(?:[0-9]{5}(?:-[0-9]{4})?|[A-Z][0-9][A-Z](?:[0-9][A-Z][0-9])?)", postal):
        raise ValueError("Enter a US ZIP code or Canadian postal code.")
    if not postal and not (city and state):
        raise ValueError("Enter a city and state or a postal code.")
    params = {}
    if city and state:
        params.update(city=city, state=state)
    if postal:
        params["zip"] = postal[:5] if postal[0].isdigit() else postal[:3]
    if amount.strip():
        value = fsn_orders.cents(amount.strip())
        if not value:
            raise ValueError("Enter a positive order amount with up to two decimal places.")
        params["orderAmount"] = f"{value // 100}.{value % 100:02}"
    return params


def search_florists(get_db, params, *, client=None):
    client = client or fsn.Client.from_environment(get_db)
    result = client.request(FIND_FLORISTS, params)
    entries = result.get("searchResult") if isinstance(result, dict) else None
    if not isinstance(entries, list):
        raise fsn.ResponseError("FSN did not return a florist directory result.")
    rows = []
    seen = {}
    for entry in entries:
        key = fsn_orders.api_id(entry.get("id")) if isinstance(entry, dict) else None
        if key is None:
            continue
        if key in seen:
            # A duplicate must not make a blocked florist selectable.
            seen[key]["blocked"] |= entry.get("blocked") is True or entry.get("blacklisted") is True
            seen[key]["preferred"] |= entry.get("preferred") is True
            continue
        row = {
            "id": key, **{name: fsn_orders.plain(entry.get(name), limit) for name, limit in (
                ("name", 200), ("contact", 200), ("phoneNumber", 50), ("address", 350),
                ("city", 100), ("state", 50), ("zip", 25))},
            "preferred": entry.get("preferred") is True,
            "blocked": entry.get("blocked") is True or entry.get("blacklisted") is True,
        }
        rows.append(row)
        seen[key] = row
    return {"environment": client.environment, "rows": rows, "truncated": False}


def read_history(get_db, environment, location, query, page):
    with closing(get_db()) as db:
        db.create_function("wire_search_fold", 1, str.casefold, deterministic=True)
        rows = db.execute(f"""WITH history AS (
            SELECT f.order_id, f.entity_id, o.increment_id AS reference,
                CASE WHEN f.phone_cancelled_at IS NOT NULL THEN 'phone_cancelled' ELSE f.state END AS state, o.detail_status AS pos_status,
                json_extract(f.details,'$.sender.name') AS sender, json_extract(f.details,'$.recipient.name') AS recipient,
                json_extract(f.details,'$.delivery_date') AS delivery_date, f.received_at AS received_at,
                f.confirmed_at, 'integration' AS source
            FROM fsn_orders f LEFT JOIN orders o USING(entity_id)
            WHERE f.environment=:environment AND (f.location_id IS NULL OR :location IS NULL OR f.location_id=:location)
              AND (f.state='rejected' OR NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=f.entity_id))
            UNION ALL
            SELECT w.remote_id, w.entity_id, w.pos_reference, w.state, w.remote_status,
                o.customer_name, o.shipping_name, o.delivery_date, o.created_at, w.completed_on, 'outbound'
            FROM wire_out_orders w JOIN orders o ON o.entity_id=w.entity_id
            WHERE w.provider='fsn' AND w.environment=:environment
              AND (:location IS NULL OR coalesce(o.selling_location_id,1)=:location)
              AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=w.entity_id)
            UNION ALL
            SELECT coalesce(nullif(trim(o.fsn_number),''),nullif(trim(o.fsn_id),'')), o.entity_id, o.increment_id,
                'pos', coalesce(nullif(o.detail_status,''),o.status),
                coalesce(nullif(o.customer_name,''),o.billing_name), o.shipping_name,
                coalesce(nullif(substr(o.delivery_date,1,10),''),o.delivery_date_disp),
                coalesce(nullif(o.created_at,''),o.order_date_disp), NULL, 'pos'
            FROM orders o
            WHERE :environment='production' AND NOT o.is_draft
              AND (:location IS NULL OR coalesce(o.selling_location_id,1)=:location)
              AND (lower(trim(coalesce(o.channel_suffix,''))) IN ('fsn-in','fsn-web')
                OR lower(coalesce(o.increment_id,'')) LIKE '%-fsn-in'
                OR lower(coalesce(o.increment_id,'')) LIKE '%-fsn-web'
                OR nullif(trim(o.fsn_number),'') IS NOT NULL OR nullif(trim(o.fsn_id),'') IS NOT NULL)
              AND coalesce(o.payment_method,'')<>'fsn-provider'
              AND NOT EXISTS (SELECT 1 FROM fsn_orders f WHERE f.entity_id=o.entity_id)
              AND NOT EXISTS (SELECT 1 FROM wire_out_orders w WHERE w.entity_id=o.entity_id)
              AND NOT EXISTS (SELECT 1 FROM refunded_order_removals r WHERE r.entity_id=o.entity_id)
              AND NOT {fsn_orders.rejected_order('o')}
        )
        SELECT h.order_id, CASE WHEN r.order_id IS NULL THEN h.entity_id END AS entity_id,
            CASE WHEN r.order_id IS NULL THEN h.reference END AS reference,
            h.state,CASE WHEN r.order_id IS NULL THEN h.pos_status ELSE 'Rejected' END AS pos_status,
            h.sender,h.recipient,h.delivery_date,h.received_at,h.confirmed_at,h.source,
            r.reason,coalesce(r.decision_name,r.decision_actor) AS rejected_by
        FROM history h LEFT JOIN fsn_orders r ON r.environment=:environment AND r.order_id=h.order_id
            AND h.source='integration' AND h.state='rejected'
        WHERE :query='' OR instr(wire_search_fold(
            coalesce(h.order_id,'')||' '||coalesce(h.reference,'')||' '||coalesce(h.sender,'')||' '||coalesce(h.recipient,'')
        ), :query)>0 ORDER BY h.received_at DESC,h.entity_id DESC,h.order_id DESC LIMIT :limit OFFSET :offset""",
            {"environment": environment, "location": location, "query": query.casefold(),
             "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE}).fetchall()
    return {"environment": environment, "rows": [dict(row) for row in rows[:PAGE_SIZE]],
            "page": page, "has_more": len(rows) > PAGE_SIZE}


def install(pos):
    @pos.app.post("/api/fsn/florists/search")
    async def fsn_florist_search(request: Request):
        if denied := await pos.guard(request):
            return denied
        if pos.DEMO_MODE:
            return fsn_orders.error("Flower Shop Network is disabled.", 409)
        try:
            params = florist_params(await json_object(request))
            if not fsn.enabled(pos.get_db):
                raise fsn.ConfigurationError("Flower Shop Network is disabled in Wire Service settings.")
            return await run_in_threadpool(search_florists, pos.get_db, params)
        except ValueError as exc:
            return fsn_orders.error(str(exc))
        except fsn.ConfigurationError as exc:
            return fsn_orders.error(str(exc), 409)
        except fsn.ResponseError as exc:
            return fsn_orders.error(str(exc), 502)

    @pos.app.get("/api/fsn/history")
    async def fsn_order_history(request: Request, q: str = "", page: int = 1):
        if denied := await pos.guard(request):
            return denied
        environment, enabled = fsn_orders.connection(pos)
        if not enabled:
            return fsn_orders.error("Flower Shop Network is disabled in Wire Service settings.", 409)
        return await run_in_threadpool(read_history, pos.get_db, environment, staff.CURRENT.get().location,
                                       q.strip()[:120], max(1, min(page, 1_000_000)))
