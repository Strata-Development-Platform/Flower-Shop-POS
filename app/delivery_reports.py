"""Printable delivery evidence shared with signed-in POS staff."""
import base64
from contextlib import closing
from html import escape

from fastapi.responses import HTMLResponse, Response

if __package__:
    from . import delivery_log as log, local_time, order_ticket, print_documents, shop_branding, staff
else:
    import delivery_log as log, local_time, order_ticket, print_documents, shop_branding, staff

HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; frame-src https://www.google.com/maps; script-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'"}


def delete_report(pos, source, record_id):
    user = staff.CURRENT.get()
    if not user or not user.admin:
        return log.error('Administrator access is required.', 403)
    with closing(pos.get_rw()) as con, con:
        con.execute('BEGIN IMMEDIATE')
        row = record(con, source, record_id)
        if row is None:
            return log.error('Delivery report was not found.', 404)
        keys = {(row['source'], row['record_id'])}
        if row['entity_id'] is not None:
            keys.add(('order', row['entity_id']))
        for kind, rid in keys:
            con.execute('''INSERT OR IGNORE INTO delivery_log_report_removals(source,record_id,removed_by,removed_at)
                VALUES(?,?,?,?)''', (kind, rid, user.id, pos.now_iso()))
        # Keep the completed delivery and immutable evidence for the audit trail.
        # Removing a report must never reopen the delivery or delete its order.
        pos.audit(con, 'delivery_log_report_removals', row['record_id'], 'delete', row['source'], 'deleted')
    return {'ok': True}


def navigation(con, source, record_id):
    row = con.execute(f'''SELECT * FROM (
        SELECT h.source,h.record_id,
            lead(h.source) OVER history AS older_source,lead(h.record_id) OVER history AS older_id,
            lag(h.source) OVER history AS newer_source,lag(h.record_id) OVER history AS newer_id
        FROM ({log.HISTORY_SQL}) h
        WINDOW history AS (ORDER BY h.log_day DESC,coalesce(h.log_clock,'') DESC,
                           h.recorded_at DESC,h.record_id DESC,h.source DESC)
        ) WHERE source=? AND record_id=?''', (source, record_id)).fetchone()
    links = []
    for direction, label, path in (('older', 'Previous delivery', 'M15 18l-6-6 6-6'),
                                   ('newer', 'Next delivery', 'M9 6l6 6-6 6')):
        arrow = f'<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="{path}"/></svg>'
        content = arrow + label if direction == 'older' else label + arrow
        if row and row[direction + '_id'] is not None:
            url = f'/api/delivery-history/report/{row[direction + "_source"]}/{row[direction + "_id"]}'
            links.append(f'<a class="report-nav-link" href="{url}" aria-label="{label}">{content}</a>')
        else:
            links.append(f'<span class="report-nav-link" aria-disabled="true">{content}</span>')
    return '<nav class="report-navigation" aria-label="Delivery report history">' + ''.join(links) + '</nav>'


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


def can_email(row):
    user = staff.CURRENT.get()
    location = row["selling_location_id"]
    return (row["entity_id"] is not None and user and user.allows("orders", location)
            and (user.location == location or user.admin and user.location is None))


def report(pos, source, record_id, pdf=False):
    with closing(pos.get_db()) as con:
        con.execute("BEGIN")
        row = record(con, source, record_id)
        if row is None:
            return log.error("Delivery report was not found.", 404)
        html = report_html(pos, con, row, printable=pdf)
    if pdf:
        try:
            document = print_documents.pdf_bytes(html)
        except ValueError as exc:
            return log.error(str(exc), 503)
        filename = f"delivery-{row['source']}-{row['record_id']}.pdf"
        return Response(document, media_type="application/pdf", headers={
            "Cache-Control": "private, no-store", "Content-Disposition": f'inline; filename="{filename}"'})
    return HTMLResponse(html, headers=HEADERS)


def report_html(pos, con, row, *, printable):
    source, record_id = row["source"], row["record_id"]
    table, key = ("delivery_log_paper", "id") if source == "paper" else ("delivery_log_proof", "entity_id")
    images = con.execute(f"SELECT photo,signature FROM {table} WHERE {key}=?", (record_id,)).fetchone()
    settings = pos.read_settings(con, branding=True, location=row["location_id"])
    logo = shop_branding.read_logo(con)
    brand = shop_branding.imprint({**settings, 'has_shop_logo': False})
    if logo is not None:
        logo_url = 'data:' + shop_branding.logo_type(logo['data']) + ';base64,' + base64.b64encode(logo['data']).decode()
        brand = f'<table class="brand-table"><tr><td class="logo-cell"><img class="shop-logo" src="{logo_url}" alt="Shop logo"></td><td class="shop-info">{brand}</td></tr></table>'
    else:
        brand = f'<div class="shop-info">{brand}</div>'
    e = lambda value: escape(str(value)) if value not in (None, "") else "Not recorded"
    user = staff.CURRENT.get()
    delete = (f'<button type="button" class="delete-report" data-delete-delivery-report data-source="{source}" data-record-id="{record_id}">Delete delivery report</button>'
              if user and user.admin else '')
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
    detail_rows, cells = [], []
    for name, value in fields:
        if name == 'Paper ticket reference' and not value:
            continue
        content = f'<dl><dt>{e(name)}</dt><dd>{e(value)}</dd></dl>'
        if name in ('Delivery address', 'Driver notes'):
            if cells:
                detail_rows.append('<tr>' + ''.join(cells) + '<td></td>' * (2 - len(cells)) + '</tr>')
                cells = []
            detail_rows.append(f'<tr><td colspan="2">{content}</td></tr>')
        else:
            cells.append(f'<td>{content}</td>')
            if len(cells) == 2:
                detail_rows.append('<tr>' + ''.join(cells) + '</tr>')
                cells = []
    if cells:
        detail_rows.append('<tr>' + ''.join(cells) + '<td></td>' * (2 - len(cells)) + '</tr>')
    details = '<table class="details-table">' + ''.join(detail_rows) + '</table>'
    practice = getattr(pos, "LIVE_DEMO", False)
    p = row["position"]
    if p:
        coords = f'{p["latitude"]:.6f}, {p["longitude"]:.6f}'
        accuracy = f' ± {p["accuracy"]:g} m' if p["accuracy"] is not None else ' (accuracy unavailable)'
        point = f'{p["latitude"]:.6f},{p["longitude"]:.6f}'
        map_url = f'https://www.google.com/maps?q={point}&amp;z=19'
        map_view = (f'<iframe class="gps-map" title="Recorded delivery location map" referrerpolicy="no-referrer" '
                    f'src="{map_url}&amp;output=embed"></iframe>') if not printable else ''
        position = (f'{map_view}<p><a target="_blank" rel="noopener noreferrer" href="{map_url}">Open map at {e(coords)}</a>{e(accuracy)}</p>'
                    f'<p>Device position reported {e(label(p["recorded_at"], row["zone"]))}; captured on submission {e(label(p["captured_at"], row["zone"]))} by {e(p["captured_driver"])}.</p>'
                    '<p>This is the device-reported position at submission, not a verified street address.</p>')
        if practice:
            position = (f'{map_view}<p><a href="{map_url}" target="_blank" rel="noopener noreferrer">'
                        f'Open map at {e(coords)}</a></p>'
                        '<p>Demo only · The pin marks the sample address. The delivery, photo and signature are simulated.</p>')
    else:
        position = '<p>No delivery location was captured for this record. Historical and office-entered deliveries may not include a device position.</p>'
    figures = ''
    for index, (kind, mime) in enumerate((("Delivery photo", "image/jpeg"), ("Recipient signature", "image/png"))):
        image = (f'<img alt="{kind}" src="data:{mime};base64,{base64.b64encode(images[index]).decode()}">'
                 if images and images[index] is not None else '<p>Not collected</p>')
        figures += f'<td><figure class="{"signature" if index else "photo"}"><h2>{kind}</h2><div class="proof-media">{image}</div></figure></td>'
    actions = tools = script = ""
    if not printable:
        base = f"/api/delivery-history/report/{source}/{record_id}"
        email = '<button type="button" class="print-button" data-email-report>Email customer</button>' if not practice and can_email(row) else ""
        home = "/pos" if practice else "/"
        actions = (f'<div class="report-actions">{navigation(con, source, record_id)}<div>{delete} '
                   f'<a href="{home}#delivery-history">Delivery Log</a></div></div>'
                   '<p id="delete-report-result" role="status" aria-live="polite"></p>')
        tools = (f'<div class="tools"><a class="print-button" href="{base}?format=pdf" target="_blank" rel="noopener">View printable PDF</a>'
                 f'{email}{ticket}</div><p id="report-email-status" role="status"></p>')
        script = '<script src="/static/delivery-report.js"></script>'
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>Delivery report {e(row['increment_id'] or row['ticket_reference'] or record_id)}</title>
    <style>
    @page{{size:letter portrait;margin:10mm}}
    *{{box-sizing:border-box}}body{{font:14px/1.3 system-ui,sans-serif;color:#19372e;max-width:900px;margin:1.5rem auto;padding:0 1rem}}
    h1{{font-size:24px;margin:0 0 .25rem}}h2{{font-size:15px;margin:0 0 .4rem}}p{{margin:.3rem 0}}a{{color:#14664b}}
    .report-header{{border-bottom:2px solid #315c49;padding-bottom:.6rem;margin-bottom:.6rem}}
    .heading-table,.brand-table{{width:100%;border-collapse:collapse;table-layout:fixed}}.heading-table td{{vertical-align:top}}.brand{{width:68%;padding-right:1rem}}.brand-table .logo-cell{{width:125px;vertical-align:middle}}.shop-info{{font-size:12px;overflow-wrap:anywhere}}
    .shop-name{{font-size:17px;font-weight:700}}.shop-logo{{width:110px;max-height:70px;object-fit:contain}}
    .report-title{{text-align:right;width:32%;overflow-wrap:anywhere}}.tools{{display:flex;gap:1rem;align-items:center;flex-wrap:wrap;margin-bottom:.6rem}}
    button{{padding:.5rem .8rem}}.details-table{{width:100%;table-layout:fixed;border-collapse:collapse}}.details-table td{{width:50%;vertical-align:top;padding:.2rem .5rem .2rem 0}}dl{{margin:0}}
    dt{{font-weight:700;font-size:.9em}}dd{{margin:.1rem 0 0;white-space:pre-wrap;overflow-wrap:anywhere}}
    section{{border:1px solid #bccdc5;padding:.6rem;margin:.5rem 0;border-radius:6px}}section,figure{{break-inside:avoid}}
    .gps-map{{width:100%;height:280px;border:0}}
    .proofs{{border:0;padding:0}}.proofs table{{width:100%;table-layout:fixed;border-collapse:collapse}}.proofs td{{width:50%;vertical-align:top;padding:0}}.proofs td+td{{padding-left:.7rem}}
    figure{{margin:0;border:1px solid #bccdc5;border-radius:6px;padding:.6rem;min-width:0}}
    .proof-media{{display:flex;align-items:center;justify-content:center;height:160px}}
    figure img{{display:block;max-width:100%;max-height:160px;object-fit:contain}}.signature img{{max-height:95px}}
    .report-actions{{display:flex;align-items:center;justify-content:space-between;gap:.7rem;flex-wrap:wrap;margin-bottom:.75rem}}
    .report-navigation{{display:flex;gap:.75rem}}.report-nav-link{{display:inline-flex;gap:.3rem;align-items:center;padding:.4rem .55rem;border:1px solid #bccdc5;border-radius:5px;text-decoration:none}}
    .report-nav-link[aria-disabled]{{opacity:.45}}.delete-report{{color:#8f2929}}
    @media(max-width:550px){{.heading-table,.heading-table>tbody,.heading-table>tbody>tr,.heading-table>tbody>tr>td{{display:block;width:100%}}.report-title{{text-align:left;margin-top:.6rem}}}}
    @media print{{
      body{{font-size:9pt;line-height:1.2;margin:0;padding:0;max-width:none}}main{{width:100%}}
      h1{{font-size:16pt}}h2{{font-size:10pt;margin-bottom:2mm}}
      .report-header{{padding-bottom:3mm;margin-bottom:3mm}}.brand{{width:68%;padding-right:4mm}}.report-title{{width:32%}}.brand-table .logo-cell{{width:29mm}}
      .shop-info{{font-size:8pt}}.shop-name{{font-size:11pt}}.shop-logo{{width:26mm;max-height:16mm}}
      .tools{{margin-bottom:2mm;font-size:8pt}}.gps-map,.print-button,.report-actions{{display:none}}a{{color:inherit}}
      section{{padding:3mm;margin:2mm 0;border-radius:2mm}}.details-table td{{padding:1mm 4mm 1mm 0}}dd{{white-space:normal}}
      .proofs{{padding:0}}.proofs td+td{{padding-left:4mm}}figure{{padding:3mm;border-radius:2mm}}
      .proof-media{{height:36mm}}figure img{{max-width:100%;max-height:36mm}}.signature img{{max-height:22mm}}
    }}</style></head>
    <body><main>{actions}
    <header class="report-header"><table class="heading-table"><tr><td class="brand">{brand}</td><td class="report-title">
    <h1>Delivery report</h1><p>{'Order #' + e(row['increment_id']) if row['increment_id'] else 'Paper ticket'}</p><p>{e(source)} delivery #{record_id}</p></td></tr></table></header>
    {tools}
    <section><h2>Delivery details</h2>{details}</section>
    <section><h2>Driver-reported delivery location</h2>{position}</section><section class="proofs"><table><tr>{figures}</tr></table></section></main>
    {script}</body></html>'''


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
