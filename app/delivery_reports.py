"""Printable delivery evidence shared with signed-in POS staff."""
import base64
from contextlib import closing
from html import escape

from fastapi.responses import HTMLResponse, Response

if __package__:
    from . import delivery_log as log, local_time, order_ticket, staff
else:
    import delivery_log as log, local_time, order_ticket, staff

HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"}


def record(con, source, record_id):
    if source not in ("order", "paper"):
        return None
    # A paper record becomes the canonical evidence after it is linked to a ticket.
    if source == "order":
        paper = con.execute("SELECT id FROM delivery_log_paper WHERE entity_id=?", (record_id,)).fetchone()
        if paper:
            source, record_id = "paper", paper[0]
    zones = {row[0]: staff.location_time_zone(con, row[0]) for row in con.execute("SELECT id FROM locations")}
    con.create_function("log_local_day", 2, lambda value, loc: log.scheduled_delivery(value, zones[loc])[0])
    con.create_function("log_local_clock", 2, lambda value, loc: log.scheduled_delivery(value, zones[loc])[1])
    row = con.execute(log.HISTORY_SQL + " WHERE r.source=? AND r.record_id=?", (source, record_id)).fetchone()
    if not row:
        return None
    result = dict(row)
    result["zone"] = zones[row["location_id"]]
    key = "entity_id" if source == "order" else "paper_id"
    position = con.execute(f"""SELECT p.*,a.name AS captured_driver FROM delivery_log_delivery_locations p
        JOIN staff_accounts a ON a.id=p.driver_id WHERE p.{key}=?""", (record_id,)).fetchone()
    result["position"] = dict(position) if position else None
    return result


def report(pos, source, record_id):
    with closing(pos.get_db()) as con:
        row = record(con, source, record_id)
        if row is None:
            return log.error("Delivery report was not found.", 404)
        source, record_id = row["source"], row["record_id"]
        table, key = ("delivery_log_paper", "id") if source == "paper" else ("delivery_log_proof", "entity_id")
        images = con.execute(f"SELECT photo,signature FROM {table} WHERE {key}=?", (record_id,)).fetchone()
    e = lambda value: escape(str(value)) if value not in (None, "") else "Not recorded"
    label = local_time.timestamp_label
    delivered = (log.paper_time_label(row["delivery_day"], row["delivery_time"]) if source == "paper"
                 else label(row["delivered_at"], row["zone"]))
    ticket = (f'<a href="/api/delivery-history/ticket/{source}/{record_id}" target="_blank" rel="noopener">Open actual ticket #{e(row["increment_id"])}</a>'
              if row["entity_id"] is not None else '<span>No linked POS ticket. An administrator can link the paper ticket in the Delivery Log.</span>')
    fields = (("Driver", row["driver"]), ("Shop location", row["location_name"]), ("Delivered", delivered),
              ("Recorded", label(row["recorded_at"], row["zone"])), ("Time zone", row["zone"]),
              ("Paper ticket reference", row["ticket_reference"]), ("Destination", row["destination"]),
              ("Delivery address", row["address"]), ("Received by", row["recipient"]),
              ("Driver notes", row["note"]), ("Driver-reported miles", row["actual_miles"]))
    details = ''.join(f'<div><dt>{e(name)}</dt><dd>{e(value)}</dd></div>' for name, value in fields)
    p = row["position"]
    if p:
        coords = f'{p["latitude"]:.6f}, {p["longitude"]:.6f}'
        accuracy = f' ± {p["accuracy"]:g} m' if p["accuracy"] is not None else ' (accuracy unavailable)'
        position = (f'<p><a target="_blank" rel="noopener noreferrer" href="https://www.google.com/maps/search/?api=1&amp;query={p["latitude"]:.6f},{p["longitude"]:.6f}">{e(coords)}</a>{e(accuracy)}</p>'
                    f'<p>Device position reported {e(label(p["recorded_at"], row["zone"]))}; captured on submission {e(label(p["captured_at"], row["zone"]))} by {e(p["captured_driver"])}.</p>'
                    '<p>This is the device-reported position at submission, not a verified street address.</p>')
    else:
        position = '<p>No delivery location was captured for this record. Historical and office-entered deliveries may not include a device position.</p>'
    figures = ''
    for index, (kind, mime) in enumerate((("Delivery photo", "image/jpeg"), ("Recipient signature", "image/png"))):
        image = (f'<img alt="{kind}" src="data:{mime};base64,{base64.b64encode(images[index]).decode()}">'
                 if images and images[index] is not None else '<p>Not collected</p>')
        figures += f'<figure><h2>{kind}</h2>{image}</figure>'
    return HTMLResponse(f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>Delivery report {e(row['increment_id'] or row['ticket_reference'] or record_id)}</title>
    <style>body{{font:16px system-ui,sans-serif;color:#19372e;max-width:1050px;margin:2rem auto;padding:0 1rem}}
    h1{{margin-bottom:.5rem}}a{{color:#14664b}}.tools{{display:flex;gap:1rem;align-items:center;flex-wrap:wrap}}
    button{{padding:.6rem 1rem}}dl{{display:grid;grid-template-columns:1fr 1fr;gap:1rem}}dt{{font-weight:bold}}dd{{margin:.2rem 0;white-space:pre-wrap;overflow-wrap:anywhere}}
    section,figure{{border:1px solid #bccdc5;padding:1rem;margin:1rem 0;border-radius:8px}}figure img{{max-width:100%;max-height:65vh;object-fit:contain}}figure{{break-inside:avoid}}
    @media(max-width:600px){{dl{{grid-template-columns:1fr}}}}@media print{{@page{{margin:13mm}}body{{margin:0;max-width:none;font-size:11pt}}.print-button{{display:none}}a{{color:inherit}}figure img{{max-height:180mm}}}}</style></head>
    <body><main><h1>Delivery report</h1><p>Order {e(row['increment_id'])} · {e(source)} delivery #{record_id}</p>
    <div class="tools"><button class="print-button" onclick="window.print()">Print or save as PDF</button>{ticket}</div>
    <section><h2>Delivery details</h2><dl>{details}</dl></section>
    <section><h2>Driver-reported delivery location</h2>{position}</section>{figures}</main></body></html>''', headers=HEADERS)


def ticket(pos, source, record_id):
    with closing(pos.get_db()) as con:
        row = record(con, source, record_id)
    if row is None or row["entity_id"] is None:
        return log.error("A POS ticket has not been linked to this delivery.", 404)
    data = pos.order_detail(row["entity_id"])
    if isinstance(data, Response):
        return data
    # Delivery readers get the same fulfillment ticket as staff without sales access.
    user = staff.CURRENT.get()
    if not user.allows("orders", data["selling_location_id"] or 1):
        for key in ("subtotal", "tax", "grand_total", "delivery_charge", "total_paid", "pos_discount",
                    "wire_out_fee", "cc_fee", "tips", "payment_method", "payment_method_print",
                    "billing_addr_raw", "billing_name", "billing_company", "customer_name", "customer_email",
                    "sender_lines", "sender_text", "sender_email"):
            data.pop(key, None)
        if data.get("sympathy_acknowledgment_automatic"):
            data.pop(order_ticket.ACK_FIELD, None)
        data["financial"] = {key: data["financial"][key] for key in ("business_date", "kind")}
        data["items"] = [{key: item[key] for key in ("name", "variant", "qty", "voided")} for item in data["items"]]
    with closing(pos.get_db()) as con:
        settings = pos.read_settings(con, branding=True, location=data["fulfillment_location_id"] or 1)
    return HTMLResponse(order_ticket.render(data, settings), headers={"Cache-Control": "private, no-store"})
