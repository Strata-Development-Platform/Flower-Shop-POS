"""Letter-size customer invoices and production work orders."""

from pathlib import Path
from decimal import Decimal, InvalidOperation

if __package__:
    from . import financials, order_intake, order_ticket, print_contacts, shop_branding
    from .receipt_printing import money, split_lines
else:
    import financials
    import order_intake
    import order_ticket
    import print_contacts
    import shop_branding
    from receipt_printing import money, split_lines


STYLE = (Path(__file__).resolve().parent / "static" / "order-print.css").read_text(encoding="utf-8")
escape = order_ticket.field


def details(values):
    rows = "".join(f"<div><dt>{label}</dt><dd>{escape(value)}</dd></div>"
                   for label, value in values if value not in (None, ""))
    return f'<dl class="details">{rows}</dl>' if rows else ""


def text_block(title, value):
    if not value or not str(value).strip():
        return ""
    return f'<section class="text-block"><h2>{title}</h2><p>{escape(value)}</p></section>'


def contact_block(title, contact, *, include_channels=False):
    if not contact.postal:
        return ""
    return (f'<section class="text-block"><h2>{title}</h2>'
            f'<address class="contact-address">{contact.html(include_channels=include_channels)}</address></section>')


def discount(value):
    amount = financials.cents(value)
    return money(-abs(amount) / 100) if amount else ""


def line_amount(item):
    subtotal = financials.cents(item.get("subtotal"))
    if subtotal is not None:
        return money((subtotal - abs(financials.cents(item.get("discount")) or 0)) / 100)
    return money(item.get("row_total"))


def item_table(items, invoice, *, include_recipe=None):
    include_recipe = not invoice if include_recipe is None else include_recipe
    headings = ["Item", "Qty", "Unit price", "Discount", "Line amount"] if invoice else ["Arrangement / item", "Qty"]
    columns = "".join(f'<th scope="col" class="{"item" if index == 0 else "number"}">{heading}</th>'
                      for index, heading in enumerate(headings))
    rows = []
    for item in items:
        if item.get("voided"):
            continue
        name = escape(item.get("name")) or "Item"
        note = " · ".join(escape(value) for value in (item.get("variant"), item.get("category")) if value)
        description = f"<strong>{name}</strong>" + (f"<small>{note}</small>" if note else "")
        if include_recipe and item.get("recipe"):
            description += f'<div class="item-recipe"><b>Recipe</b><br>{escape(item["recipe"])}</div>'
        qty = item.get("qty")
        qty = f"{qty:g}" if isinstance(qty, (int, float)) else escape(qty)
        values = [qty]
        if invoice:
            values.extend((money(item.get("price")), discount(item.get("discount")), line_amount(item)))
        cells = "".join(f'<td class="number">{value or "—"}</td>' for value in values)
        rows.append(f'<tr><td class="item">{description}</td>{cells}</tr>')
    if not rows:
        rows.append(f'<tr><td colspan="{len(headings)}">No line items on file.</td></tr>')
    return f'<table><thead><tr>{columns}</tr></thead><tbody>{"".join(rows)}</tbody></table>'


def invoice_totals(order):
    finance = order["financial"]
    paid = finance.get("paid")
    # Imported could store a charge to the account as the amount paid in its order header.
    if order.get("source") != "clone" and financials.house_tender(order):
        paid = None
    amounts = (
        ("Subtotal", money(order.get("subtotal"))),
        ("Discount", discount(order.get("pos_discount"))),
        ("Delivery", money(order.get("delivery_charge"))),
        ("Wire-out fee", money(order.get("wire_out_fee"))),
        ("Card fee", money(order.get("cc_fee"))),
        ("Tax", money(finance.get("tax")) or "To confirm"),
        ("Tip", money(order.get("tips"))),
        ("Invoice total", money(finance.get("invoice_total")) or "—"),
        ("Recorded payment", money(paid)),
        ("Recorded refund", money(finance.get("refund"))),
        ("Account collections (net)", money(finance.get("collections")) if finance.get("collections") else ""),
        ("Write-off", money(finance.get("written_off")) if finance.get("written_off") else ""),
        ("Amount due", money(finance.get("due")) or "—"),
    )
    provider = finance.get("kind") == financials.WIRE_ORDER
    if provider:
        amounts = tuple(("Order total" if label == "Invoice total" else label, amount)
                        for label, amount in amounts if label not in {"Recorded payment", "Recorded refund", "Account collections (net)", "Write-off", "Amount due"})
    emphasis = {"Invoice total": "total", "Order total": "total", "Amount due": "balance"}
    rows = "".join(f'<div class="{emphasis.get(label, "")}"><dt>{label}</dt><dd>{amount}</dd></div>'
                   for label, amount in amounts if amount)
    note = '<p>Payment handled by Flower Shop Network. Provider settlements are recorded separately.</p>' if provider else ''
    return f'<dl class="invoice-totals" aria-label="Invoice totals">{rows}</dl>{note}'


def render(order, settings, view, *, show_sender=False, paid_on=None, confirmed_paid=False, email_copy=False):
    invoice = view == "invoice"
    cancelled = order["financial"].get("kind") == "Cancelled"
    title = "Canceled ticket" if cancelled else "Invoice" if invoice else "Work order"
    reference = escape(order.get("increment_id"))
    order_date = order["financial"].get("business_date") or order.get("order_date_disp")
    pickup = order_intake.is_pickup(order)
    fulfillment = (("In-Store Pickup", order_intake.pickup_schedule(order)) if pickup else
                   ("Delivery / pickup", order_ticket.date_text(order.get("delivery_date")) or order.get("delivery_date_disp")))
    metadata = details((("Order date", order_date), fulfillment,
                        ("Order type", order.get("order_type")), ("Status", order.get("detail_status"))))
    recipient_contact = print_contacts.order_contact(order, "recipient")
    recipient = (contact_block("Recipient", recipient_contact, include_channels=True)
                 if not pickup or recipient_contact.postal or recipient_contact.channels else "")
    if invoice and not cancelled:
        primary = contact_block("Bill to", print_contacts.bill_to(order))
        secondary = recipient
        if order["financial"].get("house"):
            due_date = order["financial"].get("house_account_due_date")
            metadata += details((("Billing", "House account"), ("Terms", ("Late fee · due on posting" if order.get("order_type") == "House Account / Late Fee" else "Net 30") if due_date else None),
                                 ("Due date", due_date)))
        if (confirmed_paid or paid_on is not None) and order["financial"].get("due") == 0:
            metadata += details((("Paid on", paid_on),)) if paid_on else details((("Payment", "Paid · date unavailable"),))
        if order.get("payment_method") == "split":
            metadata += details(("Payment",f"{label} · {money(value)}") for label,value in split_lines(order))
        elif order.get("card_labels"):
            metadata += details((("Card payment", " · ".join(order["card_labels"])),))
        body = invoice_totals(order) + text_block("Card message", order.get("card_message"))
    else:
        primary = recipient
        secondary = ""
        if show_sender:
            secondary = contact_block("Sender", print_contacts.order_contact(order, "sender"), include_channels=True)
        body = details((("Designer", order.get("designer")), ("Occasion", order.get("occasion")))) + "".join(text_block(label, value) for label, value in (
            ("Pickup instructions" if pickup else "Delivery instructions", order.get("delivery_instructions")),
            ("Design notes", order.get("design_notes")),
            ("Card message", order.get("card_message")),
        ))
    stamp = ''
    if invoice and not cancelled and (confirmed_paid or paid_on is not None) and order['financial'].get('due') == 0:
        stamp = '<div class="paid-stamp"><strong>PAID</strong><span>' + ('Paid on ' + escape(paid_on) if paid_on else 'Payment date unavailable') + '</span></div>'
    content = f"""{stamp}<header class="masthead">
      <div class="imprint">{shop_branding.imprint(settings)}</div>
      <div class="document-heading"><h1>{title}</h1><div class="reference">#{reference}</div>{metadata}</div>
    </header>
    <div class="contacts">{primary}{secondary}</div>
    {item_table(order["items"], invoice and not cancelled, include_recipe=not invoice)}
    <div class="document-body">{body}</div>"""
    return document(title, view, content, reference=reference, printable=not email_copy)


def document(title, kind, content, *, reference="", hint="", printable=True):
    page_title = f"{title} {reference}".strip()
    toolbar = (f'<div class="print-toolbar">{hint}<button type="button" onclick="window.print()">'
               'Print / Save as PDF</button></div>') if printable else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title><style>{STYLE}</style></head>
<body class="{kind}">
{toolbar}
<main class="print-sheet">{content}<footer class="document-footer">Please retain this document for your records.</footer></main>
</body></html>"""


def item_description(item):
    qty = item.get("qty")
    try:
        quantity = Decimal(str(qty))
        label = format(quantity.normalize(), "f") if quantity.is_finite() and quantity > 0 else "quantity unavailable"
    except (InvalidOperation, TypeError, ValueError):
        label = "quantity unavailable"
    return f"{item.get('name') or 'Item'} x {label}"


def statement(rows, orders, items, profile, address, settings, day):
    def dollars(cents):
        return "—" if cents is None else money(cents / 100)

    table_rows = []
    for row in rows:
        eid = row["entity_id"]
        reference = escape(row["increment_id"]) if eid is not None else "Late fee"
        order = orders.get(eid, {})
        descriptions = [item_description(item) for item in items.get(eid, ()) if item.get("name") and not item.get("voided")]
        charges = sum(financials.cents(order.get(field)) or 0 for field in ("delivery_charge", "wire_out_fee", "cc_fee", "tips"))
        breakdown = (("Subtotal", financials.cents(order.get("subtotal"))), ("Tax", row.get("tax")),
                     ("Delivery & charges", charges or None))
        notes = [escape(", ".join(descriptions))]
        if eid is not None:
            if row.get("house_account_due_date"):
                notes.append(f'Due {escape(row["house_account_due_date"])} · {"Late fee" if order.get("order_type") == "House Account / Late Fee" else "Net 30"}')
            for role in ("sender", "recipient"):
                fallback = row.get("name") if role == "sender" else None
                identity = print_contacts.identity_lines(order, role, fallback)
                if identity:
                    notes.append(f"<b>{role.title()}</b> {print_contacts.markup(identity)}")
            notes.append(" · ".join(f"{escape(label)} {dollars(value)}" for label, value in breakdown if value is not None))
        extra = "".join(f"<small>{note}</small>" for note in notes if note)
        fulfillment = f'<small>Delivery / pickup {escape(row["delivery_date"])}</small>' if row.get("delivery_date") else ""
        invoice_total = dollars(row["invoice_total"]) if eid is not None else "—"
        table_rows.append(f"""<tr><td>{escape(row["business_date"]) or "—"}{fulfillment}</td>
          <td class="statement-entry"><strong>{reference}</strong>{extra}</td>
          <td class="number">{invoice_total}</td><td class="number">{dollars(row["open_balance"])}</td></tr>""")
    total = dollars(sum(row["open_balance"] for row in rows))
    store = print_contacts.profile_contact(settings.get("shop_name") or shop_branding.SETTINGS["shop_name"][0],
                                           None, "\n".join(print_contacts.lines(settings.get("shop_addr1"), settings.get("shop_addr2"))))
    customer = print_contacts.profile_contact(profile.get("name") or rows[0]["name"], profile.get("company"),
                                              address, company_first=True)
    billing_contact = " · ".join(escape(settings.get(key)) for key in ("shop_phone", "shop_email", "shop_website") if settings.get(key))
    content = f"""<header class="statement-header">
      <address class="return-address" aria-label="Store return address">{store.html()}</address>
      <address class="mailing-address" aria-label="Customer mailing address">{customer.html()}</address>
      <div class="document-heading">
        {shop_branding.logo_markup(settings)}
        <h1>Statement</h1>
        {details((("Statement date", day),))}
        <div class="statement-balance"><span>Amount due</span><strong>{total}</strong></div>
        <div class="amount-enclosed">Amount enclosed <span></span></div>
      </div>
    </header>
    <table class="statement-lines"><thead><tr><th scope="col">Order / fee date</th><th scope="col">Invoice / description</th>
      <th scope="col" class="number">Invoice total</th><th scope="col" class="number">Amount due</th></tr></thead>
    <tbody>{"".join(table_rows)}
      <tr class="statement-total"><th scope="row" colspan="3">Total amount due</th><td class="number">{total}</td></tr>
    </tbody></table>
    <p class="ledger-explanation">Thank you for your business.{(" Questions about this statement? " + billing_contact) if billing_contact else ""}</p>"""
    hint = '<span>Print on US Letter at 100% with browser headers and footers off.</span>'
    if not address:
        hint = '<span>No customer mailing address is on file.</span>'
    return document("Accounts receivable statement", "statement", content, hint=hint)
