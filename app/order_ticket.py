"""Legal landscape floral ticket and the shop's print preferences."""

from datetime import date
from html import escape, unescape
import re

if __package__:
    from . import delivery_routing, order_intake, print_contacts, shop_branding
    from .financials import date_text
    from .receipt_printing import money
else:
    import delivery_routing
    import order_intake
    import print_contacts
    import shop_branding
    from financials import date_text
    from receipt_printing import money


FONTS = {
    "arial": ("Arial", "Arial, sans-serif"),
    "times": ("Times New Roman", "'Times New Roman', serif"),
    "georgia": ("Georgia", "Georgia, serif"),
    "verdana": ("Verdana", "Verdana, sans-serif"),
}
CARD_FONTS = {**FONTS, "great_vibes": ("Great Vibes (script)", "'Great Vibes', 'Times New Roman', serif")}
FONT_CHOICES = {"ticket_shop_font": FONTS, "ticket_ack_font": CARD_FONTS, "ticket_message_font": CARD_FONTS}
MESSAGE_WEIGHTS = {"normal": "Regular", "bold": "Bold"}
SETTINGS = {
    "ticket_offset_x_mm": ("0", "Horizontal shift (mm)", "int"),
    "ticket_offset_y_mm": ("0", "Vertical shift (mm)", "int"),
    "ticket_logo_height_mm": ("13", "Logo height (mm)", "int"),
    "ticket_shop_font": ("arial", "Shop copy, address and driver slip font", "text"),
    "ticket_shop_size": ("12", "Shop copy and address size (pt)", "int"),
    "ticket_driver_size": ("16", "Driver slip size (pt)", "int"),
    "ticket_ack_font": ("times", "Sympathy acknowledgment font", "text"),
    "ticket_ack_size": ("14", "Sympathy acknowledgment size (pt)", "int"),
    "ticket_message_font": ("times", "Card message font", "text"),
    "ticket_message_size": ("20", "Card message size (pt)", "int"),
    "ticket_message_weight": ("normal", "Card message weight", "text"),
}
RANGES = {"ticket_offset_x_mm": (-6, 6), "ticket_offset_y_mm": (-6, 6), "ticket_logo_height_mm": (6, 24),
          "ticket_shop_size": (8, 18), "ticket_driver_size": (12, 20), "ticket_ack_size": (8, 20), "ticket_message_size": (8, 24)}
ACK_FIELD = "sympathy_acknowledgment"
ACK_LIMIT = 1200
PRINTED_SQL = "lower(trim(coalesce(ticket_printed,''))) IN ('yes','true','1','printed')"
SYMPATHY_OCCASION = re.compile(r"\b(?:sympathy|funeral)\b", re.IGNORECASE)
ACK_PHONE = re.compile(rf"(?<!\d){print_contacts.PHONE_NUMBER}(?!\d)", re.IGNORECASE)
ACK_PHONE_LABEL = re.compile(r"\b(?:home|cell(?:ular)?|mobile|work|office|phone|tel(?:ephone)?)\b", re.IGNORECASE)
ACK_PHONE_SEPARATOR = re.compile(r"[\s,;:/|()\[\].&·–—-]*")


def mark_printed(db, eid, timestamp):
    return db.execute(f"UPDATE orders SET ticket_printed='Yes',printed_on=? WHERE entity_id=? AND NOT ({PRINTED_SQL})",
                      (timestamp, eid)).rowcount == 1


def setting_controls(key):
    if key in RANGES:
        low, high = RANGES[key]
        return {"min": low, "max": high}
    if key == "ticket_message_weight":
        return {"options": list(MESSAGE_WEIGHTS.items())}
    fonts = FONT_CHOICES[key]
    controls = {"options": [(value, label) for value, (label, _) in fonts.items()]}
    if fonts is CARD_FONTS:
        controls["families"] = {value: family for value, (_, family) in fonts.items()}
    return controls


def validate_settings(settings):
    values = {}
    for key, (default, label, _) in SETTINGS.items():
        value = str(settings.get(key, default)).strip()
        if key in RANGES:
            low, high = RANGES[key]
            try:
                number = int(value)
                if not low <= number <= high:
                    raise ValueError
            except ValueError:
                raise ValueError(f"{label} must be a whole number between {low} and {high}.") from None
            value = str(number)
        elif key == "ticket_message_weight":
            if value not in MESSAGE_WEIGHTS:
                raise ValueError("Choose Regular or Bold for the customer card message.")
        elif value not in FONT_CHOICES[key]:
            raise ValueError(f"Choose an available font for {label.lower()}.")
        values[key] = value
    return values


def acknowledgment_text(value):
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > ACK_LIMIT:
        raise ValueError(f"The sympathy acknowledgment must be text up to {ACK_LIMIT:,} characters.")
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    return text if text.strip() else None


def saved_acknowledgment(con, eid):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='order_acknowledgments'").fetchone():
        return None
    row = con.execute("SELECT text FROM order_acknowledgments WHERE entity_id=?", (eid,)).fetchone()
    return row[0] if row else None


def save_acknowledgment(con, eid, value):
    con.execute("""CREATE TABLE IF NOT EXISTS order_acknowledgments (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id), text TEXT NOT NULL
    )""")
    if value:
        con.execute("INSERT INTO order_acknowledgments(entity_id,text) VALUES (?,?) "
                    "ON CONFLICT(entity_id) DO UPDATE SET text=excluded.text", (eid, value))
    else:
        con.execute("DELETE FROM order_acknowledgments WHERE entity_id=?", (eid,))


def field(value):
    return escape(str(value if value is not None else ""))


def labeled_values(values):
    return " · ".join(f"<b>{label}</b> {field(value)}" for label, value in values if value not in (None, ""))


def boxed_values(values):
    return "".join(f'<div class="amount-line"><b>{label}</b> {field(value)}</div>'
                   for label, value in values if value not in (None, ""))


def card_text(value):
    # Plain text from the POS: retain blank lines, spaces and indentation.
    return field(str(value or "").replace("\r\n", "\n").replace("\r", "\n"))


def fsn_money(cents, currency):
    if cents is None:
        return "Not supplied by FSN"
    units, fraction = divmod(cents, 100)
    value = f"{units:,}.{fraction:02d}"
    if currency == "USD":
        return "$" + value
    return f"{currency} {value}" if currency else value


def item_row(item, *, fsn_price=None):
    description = field(item.get("name"))
    if item.get("variant"):
        description += f" · {field(item['variant'])}"
    if item.get("recipe"):
        description += f'<div class="item-recipe"><b>Recipe</b><br>{card_text(item["recipe"])}</div>'
    if item.get("discount"):
        description += f" <small>Discount {money(item['discount'])}</small>"
    qty = item.get("qty")
    qty = f"{qty:g}" if isinstance(qty, (int, float)) else qty
    amounts = (field(fsn_price),) if fsn_price is not None else (
        money(item.get("price")), money(item.get("tax")), money(item.get("row_total")))
    values = (field(qty), description, field(item.get("category")), *amounts)
    return "<tr>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>"


def directions_control(order):
    destination = order.get("directions_destination")
    if not destination or order_intake.is_pickup(order):
        return ""
    url = delivery_routing.directions_url(order.get("directions_origin"), destination)
    if not url:
        return '<span>Set the fulfillment location address to open delivery directions.</span>'
    return (
        f'<a id="ticket-directions" href="{escape(url)}" target="_blank" rel="noopener noreferrer" '
        """onclick="window.open(this.href, '_blank', 'popup,width=1040,height=790,noopener,noreferrer'); return false;">"""
        "Delivery directions ↗</a>"
    )


def acknowledgment_lines(value):
    text = print_contacts.BREAK.sub("\n", unescape(value or "")).strip()
    result = []
    for line in text.splitlines():
        part = " ".join(line.split())
        if not part:
            result.append("")
        else:
            numbers = ACK_PHONE.findall(part)
            remainder = ACK_PHONE_LABEL.sub("", ACK_PHONE.sub("", part))
            if numbers and ACK_PHONE_SEPARATOR.fullmatch(remainder):
                result.extend(numbers)
            else:
                result.extend(print_contacts.postal_lines(part))
    return "\n".join(result)


def automatic_acknowledgment(order, sender, buyer_phone=None):
    if not SYMPATHY_OCCASION.search(str(order.get("occasion") or "")):
        return None
    numbers = [number for line in sender.channels if not print_contacts.EMAIL.fullmatch(line)
               for number in ACK_PHONE.findall(line)]
    value = acknowledgment_lines("\n".join((*sender.postal, *numbers)))
    buyer = order.get("billing_name") or order.get("customer_name")
    if (buyer_phone and buyer and sender.postal and
            print_contacts.comparable(sender.postal[0]) == print_contacts.comparable(buyer)
            and not any(ACK_PHONE.fullmatch(line) for line in value.splitlines())):
        value = "\n".join(filter(None, (value, *ACK_PHONE.findall(str(buyer_phone)))))
    return value[:ACK_LIMIT].rstrip() or None


def shop_copy_heading(order):
    """Use the fulfillment date, recipient (or pickup buyer), and ticket reference."""
    pickup = order_intake.is_pickup(order)
    kind = "Pickup" if pickup else "Delivery"
    if not pickup:
        order_type = str(order.get("order_type") or "")
        if re.search(r"\bwire[\s-]+out\b", order_type, re.I):
            kind = "Wire Out"
        elif re.search(r"(?:^|/)\s*Taken\s*$", order_type, re.I):
            kind = "Taken"
    day = date_text(order.get("delivery_date")) or date_text(order.get("delivery_date_disp"))
    try:
        parsed = date.fromisoformat(day)
        month = ("Jan.", "Feb.", "Mar.", "Apr.", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec.")[parsed.month - 1]
        formatted = f"{parsed.strftime('%A')}, {month} {parsed.day}, {parsed.year}"
    except (TypeError, ValueError):
        formatted = "Date not recorded"
    if pickup:
        formatted += " · " + order_intake.pickup_schedule(order).split(" · ", 1)[-1]
    name = order.get("shipping_name")
    if not name and pickup:
        sender = print_contacts.order_contact(order, "sender")
        name = (sender.postal[0] if sender.postal else None) or order.get("billing_name") or order.get("customer_name")
    parts = [kind, formatted]
    if name and str(name).strip():
        parts.append(" ".join(str(name).split()))
    return " - ".join(parts)


def render(order, settings, *, calibration=False, fsn_details=None):
    prefs = validate_settings(settings)
    style = [f"left:{prefs['ticket_offset_x_mm']}mm", f"top:{prefs['ticket_offset_y_mm']}mm",
             f"--logo-height:{prefs['ticket_logo_height_mm']}mm", f"--message-weight:{prefs['ticket_message_weight']}",
             f"--driver-size:{prefs['ticket_driver_size']}pt"]
    for panel in ("shop", "ack", "message"):
        key = f"ticket_{panel}_font"
        style += [f"--{panel}-font:{FONT_CHOICES[key][prefs[key]][1]}",
                  f"--{panel}-size:{prefs[f'ticket_{panel}_size']}pt"]
    if prefs["ticket_ack_font"] == "great_vibes":
        style.append("--ack-weight:normal")
    reference = field(order.get("increment_id"))
    finance = order["financial"]
    cancelled = finance.get("kind") == "Cancelled"
    order_date = finance.get("business_date") if order.get("source") == "clone" else order.get("order_date_disp")
    order_date = order_date or finance.get("business_date") or date_text(order.get("created_at"))
    delivery = date_text(order.get("delivery_date")) or order.get("delivery_date_disp") or order.get("delivery_date")
    order_type = order.get("order_type")
    pickup = order_intake.is_pickup(order)
    fulfillment = ("In-Store Pickup", order_intake.pickup_schedule(order)) if pickup else ("Delivery / pickup", delivery)
    heading_date = labeled_values((("Pickup" if pickup else "Delivery", delivery or "Not recorded"),))
    instructions_heading = "Pickup instructions" if pickup else "Delivery instructions"
    sender = print_contacts.order_contact(order, "sender")
    recipient = print_contacts.order_contact(order, "recipient")
    recipient_phones = tuple(value for value in recipient.channels if print_contacts.PHONE.fullmatch(value))
    first_card_recipient = print_contacts.Contact(recipient.postal, recipient_phones)
    has_recipient = bool(recipient.postal or recipient.channels)
    recipient_block = (f'<h3>Recipient</h3><address class="contact-address">{recipient.html(include_channels=True)}</address>'
                       if has_recipient or not pickup else "")
    sender_phones = tuple(value for value in sender.channels if print_contacts.PHONE.fullmatch(value))
    sender_identity = print_contacts.identity_lines(order, "sender")
    delivery_sender = print_contacts.Contact(sender_identity, sender_phones)
    sender_block = (f'<h3>Sender</h3><address class="contact-address">{delivery_sender.html(include_channels=True)}</address>'
                    if delivery_sender.postal or delivery_sender.channels else "")
    if pickup:
        destination = f'<p class="destination">{labeled_values((fulfillment,))}</p>'
        if first_card_recipient.postal or first_card_recipient.channels:
            destination += f'<address class="contact-address"><b>Recipient</b><br>{first_card_recipient.html(include_channels=True)}</address>'
    else:
        destination = f'<address class="contact-address destination">{first_card_recipient.html(include_channels=True)}</address>'
    instructions = field(order.get("delivery_instructions"))
    design_notes = field(str(order.get("design_notes") or "").strip())
    message = card_text(order.get("card_message"))
    ack = card_text(order.get(ACK_FIELD))
    script_font = ((ack and prefs["ticket_ack_font"] == "great_vibes") or
                   (message and prefs["ticket_message_font"] == "great_vibes"))
    font_link = '<link rel="stylesheet" href="/static/card-fonts.css">' if script_font else ""
    acknowledgment_brand = (f'<div class="ack-brand">{shop_branding.logo_markup(settings)}'
                            f'<div class="ack-shop-info">{shop_branding.imprint({**settings, "has_shop_logo": False}, include_email=False, website_below_name=True)}</div></div>')
    return_address = shop_branding.imprint(settings, include_email=False, website_below_name=True)
    items = [item for item in order["items"] if not item.get("voided")]
    status = "Canceled ticket" if cancelled else order.get("detail_status") or order.get("status")
    order_details = labeled_values((("Ordered", order_date), fulfillment if pickup else ("", None), ("Type", order_type),
                                    ("Status", status)))
    staff = labeled_values((("Taken by", order.get("employee")), ("Designer", order.get("designer")),
                            ("Occasion", order.get("occasion")), ("Wire service ref", order.get("fsn_number"))))
    method = order.get("payment_method_print") or str(order.get("payment_method") or "").replace("_", " ").capitalize()
    if fsn_details is None:
        amount_headings = ("Unit price", "Tax", "Line total")
        rows = "".join(item_row(item) for item in items)
        charges = boxed_values((label, money(value)) for label, value in (
            ("Subtotal", order.get("subtotal")), ("Discount", order.get("pos_discount")),
            ("Delivery", order.get("delivery_charge")), ("Wire out fee", order.get("wire_out_fee")),
            ("Credit-card fee", order.get("cc_fee")), ("Tax", finance.get("tax")), ("Tip", order.get("tips"))))
        due_date = finance.get("house_account_due_date")
        totals = boxed_values((("Total", money(finance.get("invoice_total"))),
                                 ("Payment method", method if not due_date else None),
                                 ("Billing", "House account · Net 30" if due_date else None), ("Due date", due_date),
                                 ("Recorded paid", money(finance.get("paid")) or "Unknown"),
                                 ("Refund", money(finance.get("refund"))), ("Balance due", money(finance.get("due")))))
    else:
        currency = fsn_details.get("currency")
        prices = {line: item.get("price_cents") for line, item in enumerate(fsn_details.get("items", []), 1)}
        taxes = [tax.get("cents") for tax in fsn_details.get("taxes", [])]
        total_tax = sum(taxes) if taxes and None not in taxes else None
        discount = fsn_details.get("discount_cents")
        amount_headings = ("FSN item price",)
        rows = "".join(item_row(item, fsn_price=fsn_money(prices.get(item["line_no"]), currency)) for item in items)
        charges = boxed_values((("Delivery", fsn_money(fsn_details.get("delivery_cents"), currency)),
                                 ("Tax", fsn_money(total_tax, currency)),
                                 ("FSN discount", fsn_money(discount, currency) if discount is not None else None)))
        totals = boxed_values((("FSN fill value", fsn_money(fsn_details.get("fill_cents"), currency)),
                                 ("Payment method", method)))
    amount_columns = "".join(f'<th scope="col">{heading}</th>' for heading in amount_headings)
    delivery_details = labeled_values((fulfillment if pickup else ("", None), ("Type", None if pickup else order_type)))
    slip = "Pickup slip" if pickup else "Driver slip"
    signature = "Pickup signature" if pickup else "Delivery signature"
    work_order = (f'<a href="/print/{int(order["entity_id"])}/workorder" target="_blank" rel="noopener">'
                  'Open work order</a>' if not calibration else '')
    guide = "Use the dashed boxes to check where the content lands." if calibration else ""
    title = "Ticket alignment test" if calibration else f"Order ticket {reference}"
    print_status = "" if calibration else """
  <button type="button" id="restore-ticket-print-confirmation" hidden>Turn print confirmation back on</button>
  <button type="button" id="retry-ticket-print-record" hidden>Retry recording print</button>
  <p id="ticket-print-status" role="status"></p>"""
    confirm_print = ""
    if not calibration and not order.get("ticket_is_printed"):
        confirm_print = f"""<dialog id="ticket-print-confirmation" data-order="{int(order['entity_id'])}"
  aria-labelledby="ticket-print-confirmation-title">
  <h2 id="ticket-print-confirmation-title">Did the ticket print?</h2>
  <label><input type="checkbox" id="skip-ticket-print-confirmation" aria-describedby="skip-ticket-print-help">
    Skip future confirmations on this browser</label>
  <p id="skip-ticket-print-help">Closing the browser print dialog will mark the ticket printed, even if you cancel.</p>
  <div class="ticket-confirm-actions">
    <button type="button" id="leave-ticket-unprinted">Leave unprinted</button>
    <button type="button" id="confirm-ticket-printed">Mark printed</button>
  </div>
  <p id="ticket-print-confirmation-status" role="alert"></p>
</dialog>"""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>{font_link}<link rel="stylesheet" href="/static/order-ticket.css"></head><body>
<header class="toolbar">
  <div><h1>{title}</h1><p>Legal · Landscape · 100% scale · Turn off headers and footers. {guide}</p></div>
  <button type="button" id="print-ticket" disabled>Print {"alignment test" if calibration else "ticket"}</button>
  {print_status}
  {work_order}
  {directions_control(order) if not calibration else ""}
  <p id="ticket-warning" role="alert" hidden></p>
</header>
{confirm_print}
<p class="print-fit-warning">The ticket exceeds the available print space. Review the panel warnings on the ticket screen.</p>
<main class="sheet{' calibration' if calibration else ''}">
  <div class="registration" style="{field(';'.join(style))}">
    <section class="panel address" data-fit="envelope address" data-min-size="10">
      <div class="card-content"><div class="return-address">{return_address}</div>{destination}</div>
    </section>
    <section class="panel acknowledgment" aria-label="Sympathy acknowledgment card" data-fit="sympathy acknowledgment" data-min-size="10">
      {f'<div class="card-content">{acknowledgment_brand}<div class="lines ack-text">{ack}</div></div>' if ack else ''}
    </section>
    <section class="panel enclosure" aria-label="Enclosure card" data-fit="customer message" data-min-size="8"><div class="card-content lines">{message}</div></section>
    <section class="panel store" data-fit="shop copy" data-min-size="10">
      <div class="shop-content">
      <h2 class="ticket-heading shop-ticket-heading"><span>{field(shop_copy_heading(order))}</span> <span class="ticket-reference">#{reference}</span></h2><p><b>Shop copy · {shop_branding.shop_name(settings)}</b> · {order_details}</p>
      {f'<p>{staff}</p>' if staff else ''}
      <table><thead><tr><th scope="col">Qty</th><th scope="col">Description</th><th scope="col">Category</th>
        {amount_columns}</tr></thead><tbody>{rows}</tbody></table>
      {f'<div class="shop-design-notes"><h3>Design notes</h3><div class="lines">{design_notes}</div></div>' if design_notes else ''}
      <div class="shop-summary" style="--summary-columns:{4 if recipient_block else 3}">
        <div class="summary-box"><h3>Sender</h3><address class="contact-address">{sender.html(include_channels=True)}</address></div>
        {f'<div class="summary-box">{recipient_block}</div>' if recipient_block else ''}
        <div class="summary-box summary-message"><h3>Card message</h3><div class="lines" data-shop-message>{message}</div>
          <div data-shop-message-reference hidden>See enclosure card for the full message.</div></div>
        <div class="summary-box summary-finance"><h3>Payment summary</h3>
          {f'<div class="charges">{charges}</div>' if charges and not cancelled else ''}
          {f'<div class="totals">{totals}</div>' if not cancelled else '<p>Canceled ticket</p>'}</div>
      </div>
      </div>
      {f'<div class="shop-instructions"><b>{instructions_heading}:</b> <span class="lines">{instructions}</span></div>' if instructions else ''}
    </section>
    <section class="panel driver">
      <div class="driver-details" data-fit="{slip.lower()}" data-min-size="12">
        <div class="driver-top"><h2 class="ticket-heading"><span class="ticket-reference">{reference}</span><span class="ticket-date">{heading_date}</span></h2><p><b>{slip}</b>{' · ' + delivery_details if delivery_details else ''}</p>{recipient_block}{sender_block}</div>
        {f'<div class="driver-instructions"><h3>{instructions_heading}</h3><div class="lines">{instructions}</div></div>' if instructions else ''}
      </div>
      <div class="signature">{signature}</div>
    </section>
  </div>
</main>
<script src="/static/order-ticket.js"></script></body></html>"""


def calibration_ticket(settings):
    return render({
        "increment_id": "SAMPLE", "order_date_disp": "2026-11-11", "delivery_date": "2026-11-15",
        "order_type": "Phone / Delivery", "detail_status": "Order Received", "occasion": "Sympathy",
        "sender_text": "Sample Sender\n42 Example Lane\nSample City, SC 29000",
        "recipient_text": "Sample Recipient\nExample Memorial Chapel\n100 Example Lane\nSuite 4\nSample City, SC 29000\n(555) 010-0100",
        ACK_FIELD: "Sample Sender\nExample Company\n42 Example Lane, Sample City, SC 29000",
        "card_message": "Our thoughts are with you.\nWith love, your friends",
        "delivery_instructions": "Ring the front bell.", "payment_method_print": "Cash", "subtotal": 50,
        "items": [{"qty": 1, "name": "Seasonal arrangement", "category": "Sympathy", "price": 50,
                   "tax": 3.50, "row_total": 53.50}],
        "financial": {"invoice_total": 53.50, "tax": 3.50, "paid": 53.50, "due": 0},
    }, settings, calibration=True)
