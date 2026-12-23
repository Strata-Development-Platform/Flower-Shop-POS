"""Event contract templates, snapshots and print rendering."""

from datetime import date, datetime
from decimal import Decimal, DecimalException
from html import escape
import hashlib
import json
from pathlib import Path
import re

if __package__:
    from . import proposal_components, financials, order_pricing, print_contacts, shop_branding
    from .receipt_printing import money
else:
    import financials
    import proposal_components
    import order_pricing
    import print_contacts
    import shop_branding
    from receipt_printing import money


SCHEMA = Path(__file__).resolve().parents[1] / "src" / "schema_proposals.sql"
LAYOUTS = {"event": "Garden Event", "wedding": "Wedding", "dinner": "Dinner", "corporate": "Corporate"}
PRINT_FORMATS = {"contract": "Proposal", "itemized": "Itemized list", "worksheet": "Worksheet",
                 "shopping-list": "Shopping list"}
DEFAULTS = {
    "event": ("General event", "event", "Event Floral Agreement", "Flowers and services"),
    "wedding": ("Wedding", "wedding", "Wedding Floral Agreement", "Wedding flowers"),
    "dinner": ("Dinner", "dinner", "Dinner Floral Proposal", "Table arrangements"),
    "corporate": ("Corporate", "corporate", "Corporate Event Floral Agreement", "Event services"),
}
CONTRACT_FIELDS = {"terms", "cancellation_fee", "cancellation_notice_days", "shopping_list", "deposit", "venue"}
DEPOSIT_LABELS = {"retainer": "Retainer", "deposit": "Deposit"}


def table_exists(con, name):
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def text(value, label, limit, *, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{label} must be text up to {limit:,} characters.")
    value = value.strip()
    if required and not value:
        raise ValueError(f"Enter {label.lower()}.")
    return value


def contract_terms(body, previous):
    terms = text(body.get("terms", previous.get("terms")), "Contract terms", 8000)
    try:
        fee = (financials.cents(order_pricing.amount(body["cancellation_fee"], "Late cancellation fee"))
               if "cancellation_fee" in body else previous.get("cancellation_fee_cents"))
    except DecimalException:
        raise ValueError("Enter a valid late cancellation fee.") from None
    days = body.get("cancellation_notice_days", previous.get("cancellation_notice_days"))
    if fee:
        try:
            days = int(str(days))
            if days < 1 or days > 3660:
                raise ValueError
        except ValueError:
            raise ValueError("Enter the whole number of days before the event for the cancellation fee.") from None
    return {"terms": terms, "cancellation_fee_cents": fee or None, "cancellation_notice_days": days if fee else None}


def deposit_terms(value):
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("kind") not in tuple(DEPOSIT_LABELS):
        raise ValueError("Choose retainer or deposit.")
    label = DEPOSIT_LABELS[value["kind"]]
    apply_to_total = value.get("apply_to_total", False)
    if type(apply_to_total) is not bool:
        raise ValueError("Choose whether to apply the payment toward the proposal total.")
    amount = order_pricing.amount(value.get("amount"), f"{label} amount")
    if amount <= 0:
        raise ValueError(f"Enter a positive {label.lower()} amount.")
    due = value.get("due_date")
    if due:
        try:
            due = date.fromisoformat(due).isoformat()
        except (TypeError, ValueError):
            raise ValueError(f"Enter a valid {label.lower()} due date.") from None
    return {"kind": value["kind"], "amount_cents": int(amount * 100), "due_date": due or None,
            "conditions": text(value.get("conditions"), f"{label} conditions", 8000),
            "apply_to_total": apply_to_total}



def venue_details(value):
    if not isinstance(value, dict):
        raise ValueError("Enter valid venue information.")
    limits = {"address1": 240, "address2": 240, "city": 120, "state": 80, "zip": 20,
              "phone": 60, "notes": 4000}
    return {key: text(value.get(key), "Venue " + key, limit) for key, limit in limits.items()}


def validate_template(body):
    layout = body.get("layout")
    if layout not in tuple(LAYOUTS):
        raise ValueError("Choose a contract layout.")
    return {"name": text(body.get("name"), "Event type name", 80, required=True), "layout": layout,
            "heading": text(body.get("heading"), "Contract heading", 100, required=True),
            "introduction": text(body.get("introduction"), "Contract introduction", 1500),
            "section": text(body.get("section"), "First section name", 80) or "Flowers and services",
            **contract_terms(body, {})}


def template_key(name):
    key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not key:
        raise ValueError("Use a name with letters or numbers for the event type.")
    return key


def templates(con):
    rows = {key: {"name": name, "layout": layout, "heading": heading, "section": section, "introduction": "",
                  **contract_terms({}, {})} for key, (name, layout, heading, section) in DEFAULTS.items()}
    if table_exists(con, "proposal_templates"):
        rows.update((row[0], json.loads(row[1])) for row in con.execute("SELECT type,config FROM proposal_templates"))
    return rows


def save_template(con, key, template):
    con.execute("CREATE TABLE IF NOT EXISTS proposal_templates (type TEXT PRIMARY KEY, config TEXT NOT NULL)")
    con.execute("INSERT INTO proposal_templates VALUES (?,?) ON CONFLICT(type) DO UPDATE SET config=excluded.config",
                (key, json.dumps(template, ensure_ascii=False)))


def saved_contract(con, pid):
    if table_exists(con, "proposal_contracts"):
        row = con.execute("SELECT snapshot FROM proposal_contracts WHERE proposal_id=?", (pid,)).fetchone()
        return json.loads(row[0]) if row else None
    return None


def save_contract(con, pid, snapshot):
    con.execute("""CREATE TABLE IF NOT EXISTS proposal_contracts (
        proposal_id INTEGER PRIMARY KEY REFERENCES proposals(entity_id), snapshot TEXT NOT NULL
    )""")
    con.execute("INSERT INTO proposal_contracts VALUES (?,?) ON CONFLICT(proposal_id) DO UPDATE SET snapshot=excluded.snapshot",
                (pid, json.dumps(snapshot, ensure_ascii=False)))


def date_value(value):
    if value in (None, ""):
        return None
    try:
        return datetime.fromisoformat(value).isoformat(sep=" ", timespec="minutes")
    except (ValueError, TypeError):
        raise ValueError("Enter a valid event date and time.") from None


def item_amounts(qty, price):
    try:
        qty = order_pricing.amount(1 if qty in (None, "") else qty, "Quantity")
        price = order_pricing.amount(price, "Quoted unit price")
        if qty <= 0:
            raise ValueError("Quantity must be greater than zero.")
        return float(qty), float(price), float(order_pricing.cents(qty * price))
    except DecimalException:
        raise ValueError("The proposal item amount exceeds the supported precision.") from None


def pricing_review(con, proposal, contract):
    """Bind a review to this proposal, its current amounts and its actual lines."""
    if proposal["source"] not in {"floranext", "clone"} or not table_exists(con, "proposal_items"):
        return None
    # POS labor is a real taxable charge. Never turn it into a nontaxable fee.
    if proposal["source"] == "clone" and proposal["labor"] not in (0, None):
        return None
    items = [dict(r) for r in con.execute(
        "SELECT * FROM proposal_items WHERE proposal_id=? ORDER BY id", (proposal["entity_id"],))]
    previous = contract.get("reviewed_pricing")
    if not items and not previous:
        return None
    amounts = [financials.cents(item["row_total"]) for item in items]
    if any(amount is None or amount < 0 for amount in amounts):
        return None
    fields = ("entity_id", "source", "location_id", "primary_customer_id", "title", "event_date",
              "subtotal", "labor", "tax_percentage", "tax_amount", "grand_total", "total_paid_amount")
    data = [[proposal[key] for key in fields], previous, contract.get("service_fees"), items]
    revision = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return {"revision": revision, "subtotal_cents": sum(amounts), "item_count": len(items)}


def checked_cents(value, label, *, positive=False):
    if type(value) is not int or not int(positive) <= value <= 99_999_999:
        minimum = "$0.01" if positive else "$0.00"
        raise ValueError(f"Enter {label} between {minimum} and $999,999.99 in whole cents.")
    return value


def reviewed_amounts(proposal, subtotal, charges, tax):
    if tax > subtotal:
        raise ValueError("Tax cannot exceed the item subtotal.")
    total = checked_cents(subtotal + sum(item["amount_cents"] for item in charges) + tax, "a total")
    if total < (financials.cents(proposal["total_paid_amount"]) or 0):
        raise ValueError("The new total would be below the payments already applied.")
    return {"subtotal_cents": subtotal, "charges": charges, "tax_cents": tax, "total_cents": total}


def validate_charges(charges):
    if not isinstance(charges, list) or len(charges) > 20:
        raise ValueError("Enter up to 20 separate charges.")
    clean = []
    for charge in charges:
        if not isinstance(charge, dict) or set(charge) != {"label", "amount_cents"}:
            raise ValueError("Each charge needs a label and an amount.")
        label = text(charge["label"], "Charge label", 120, required=True)
        if not label.isprintable():
            raise ValueError("Use a single line of text for each charge label.")
        clean.append({"label": label, "amount_cents": checked_cents(charge["amount_cents"], "a charge", positive=True)})
    return clean


def fees(contract):
    reviewed = contract.get("reviewed_pricing")
    return reviewed["charges"] if reviewed else contract.get("service_fees", [])


def fee_editor(proposal, contract):
    """Only expose a fee edit when the existing total is fully accounted for."""
    reviewed = contract.get("reviewed_pricing")
    if proposal["source"] != "clone" and not reviewed:
        return None
    saved = fees(contract)
    subtotal, tax, total, paid = (financials.cents(proposal[key]) for key in
                                  ("subtotal","tax_amount","grand_total","total_paid_amount"))
    labor = 0 if reviewed else financials.cents(proposal["labor"]) or 0
    if subtotal is None or tax is None or total is None:
        return None
    fixed = subtotal + labor + tax
    if fixed + sum(item["amount_cents"] for item in saved) != total:
        return None
    snapshot = [proposal["entity_id"], proposal["location_id"], subtotal, labor, tax, total, paid, saved, reviewed]
    revision = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    return {"revision": revision, "fixed_cents": fixed, "paid_cents": paid or 0, "charges": saved}


def update_fees(con, proposal, contract, editor, body):
    if set(body) != {"fee_revision", "service_fees"}:
        raise ValueError("Save service fees separately from other proposal edits.")
    charges = validate_charges(body["service_fees"])
    total = checked_cents(editor["fixed_cents"] + sum(item["amount_cents"] for item in charges), "a total")
    if total < editor["paid_cents"]:
        raise ValueError("The new total would be below payments already applied.")
    pid = proposal["entity_id"]
    if contract.get("reviewed_pricing"):
        pricing = {**contract["reviewed_pricing"], "charges": charges, "total_cents": total}
        save_pricing(con, pid, contract, pricing)
    else:
        save_contract(con, pid, {**contract, "service_fees": charges})
        con.execute("UPDATE proposals SET grand_total=? WHERE entity_id=?", (total/100, pid))
    return {"charges": charges, "total_cents": total}


def validate_pricing(proposal, review, body):
    if set(body) != {"revision", "tax_cents", "total_cents", "charges"}:
        raise ValueError("Submit only the reviewed charges, tax, total and revision.")
    clean = validate_charges(body["charges"])
    # Preserve the quoted tax down to the cent. Verify the rate is usable for future line edits.
    order_pricing.rate(proposal["tax_percentage"], "Proposal tax rate")
    pricing = reviewed_amounts(proposal, review["subtotal_cents"], clean, checked_cents(body["tax_cents"], "tax"))
    if pricing["total_cents"] != checked_cents(body["total_cents"], "a total"):
        raise ValueError("The reviewed total must equal the item subtotal plus charges and tax.")
    return pricing


def save_pricing(con, pid, contract, pricing):
    snapshot = {**contract, "reviewed_pricing": pricing}
    snapshot.pop("service_fees", None)
    save_contract(con, pid, snapshot)
    con.execute("UPDATE proposals SET subtotal=?,tax_amount=?,grand_total=? WHERE entity_id=?",
                (pricing["subtotal_cents"] / 100, pricing["tax_cents"] / 100, pricing["total_cents"] / 100, pid))


def recalculate(con, pid):
    row = con.execute("SELECT source,labor,tax_percentage,total_paid_amount FROM proposals WHERE entity_id=?", (pid,)).fetchone()
    if not row:
        return
    contract = saved_contract(con, pid) or {}
    reviewed = contract.get("reviewed_pricing")
    if row["source"] != "clone" and not reviewed:
        return
    items = con.execute("SELECT row_total FROM proposal_items WHERE proposal_id=?", (pid,))
    subtotal_cents = sum(financials.cents(item[0]) or 0 for item in items)
    subtotal = Decimal(subtotal_cents) / 100
    if reviewed:
        if subtotal_cents == reviewed["subtotal_cents"]:
            return
        # A different item subtotal invalidates the old quoted tax, not the fixed fees.
        rate = order_pricing.rate(row["tax_percentage"], "Proposal tax rate")
        tax = order_pricing.cents(subtotal * rate / 100)
        pricing = reviewed_amounts(row, subtotal_cents, reviewed["charges"], int(tax * 100))
        save_pricing(con, pid, contract, pricing)
        return reviewed, pricing
    before_tax = subtotal + order_pricing.amount(row["labor"], "Labor")
    rate = order_pricing.rate(row["tax_percentage"], "Proposal tax rate")
    tax = order_pricing.cents(before_tax * rate / 100)
    total = before_tax + tax + Decimal(sum(fee["amount_cents"] for fee in fees(contract))) / 100
    if fees(contract) and total < Decimal(financials.cents(row["total_paid_amount"]) or 0) / 100:
        raise ValueError("The new total would be below payments already applied.")
    con.execute("UPDATE proposals SET subtotal=?,tax_amount=?,grand_total=? WHERE entity_id=?",
                (float(subtotal), float(tax), float(total), pid))


def grouped_items(sections, items):
    grouped = {section["id"]: (section["name"], []) for section in sections}
    for item in items:
        section = grouped.get(item["section_id"]) or grouped.setdefault(None, ("Flowers and services", []))
        section[1].append(item)
    return [(name, rows) for name, rows in grouped.values() if rows]


def print_document(title, content):
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{escape(title)}</title><link rel="stylesheet" href="/static/proposal-contract.css"></head>
<body><div class="print-bar"><button type="button" onclick="window.print()">Print / Save as PDF</button></div>
{content}</body></html>"""


def sample_contract(layout, settings):
    name, _, heading, section = DEFAULTS[layout]
    proposal = {"entity_id": -1, "source": "clone", "title": f"Sample {name.lower()}",
                "event_date": "2027-06-12 18:00", "location_name": "Example venue",
                "subtotal": 250, "tax_amount": 17.50, "grand_total": 267.50, "total_paid_amount": 0}
    contract = {"name": name, "layout": layout, "heading": heading, "customer": {"name": "Example customer"}}
    items = [{"section_id": 1, "name": "Seasonal centerpiece", "qty": 5, "price": 50, "row_total": 250,
              "description": "Seasonal flowers and foliage in a low vessel."}]
    return render(proposal, contract, [{"id": 1, "name": section}], items, settings, sample=True)


def reference_images(pid, images):
    if not images:
        return ""
    figures = []
    for image in images:
        title = escape(image["title"])
        caption = f'<div class="lines">{escape(image["caption"])}</div>' if image["caption"] else ""
        figures.append(f'''<figure><img src="/api/proposal/{pid}/images/{image['id']}" alt="{title}">
<figcaption><strong>{title}</strong>{caption}</figcaption></figure>''')
    return f'<section class="proposal-reference-images"><h3>Reference images</h3>{"".join(figures)}</section>'


def render_staff_copy(proposal, contract, sections, items, settings, variant, *, images=()):
    def e(value):
        return escape(str(value if value is not None else ""))

    title = PRINT_FORMATS[variant]
    details = []
    if variant == "worksheet" and proposal.get("notes"):
        details.append(f'<p class="lines"><strong>Notes</strong><br>{e(proposal["notes"])}</p>')
    if variant != "itemized" and proposal.get("instructions"):
        details.append(f'<p class="lines"><strong>Special instructions</strong><br>{e(proposal["instructions"])}</p>')
    if variant == "shopping-list":
        lines = proposal_components.shopping_list(items)
        lines += [line.strip() for line in (contract.get("shopping_list") or "").splitlines() if line.strip()]
        details.append("<ul>" + "".join(f"<li>{e(line)}</li>" for line in lines) + "</ul>"
                       if lines else "<p>No flowers or supplies have been added.</p>")
    else:
        worksheet = variant == "worksheet"
        groups = grouped_items(sections, items)
        for name, lines in groups:
            rows = []
            for item in lines:
                columns = f"<td>{e(item['name'])}</td><td>{e(item['qty'])}</td>"
                if worksheet:
                    recipe = item.get("recipe") or {}
                    details_per_item = [item.get("description"), recipe.get("notes")]
                    details_per_item.extend(f"{line['qty']} × {line['name']} — {line['label'] or '(unlabeled)'}"
                                            for line in recipe.get("lines", []))
                    notes = "<br>".join(e(value) for value in details_per_item if value)
                    columns += f"<td>{money(item['price'])}</td><td>{notes}</td>"
                rows.append(f"<tr>{columns}</tr>")
            extra = "<th>Unit price</th><th>Design notes</th>" if worksheet else ""
            details.append(f"<h3>{e(name)}</h3><table><thead><tr><th>Item</th><th>Qty</th>{extra}</tr></thead>"
                           f"<tbody>{''.join(rows)}</tbody></table>")
        if not groups:
            details.append("<p>No proposal items have been added.</p>")
    if variant == "itemized":
        details.append('<div class="signatures"><div>Print name</div><div>Signature</div></div>')
    return print_document(f"{proposal['title']} · {title}", f"""<main class="contract staff-copy {variant}">
<header>{shop_branding.imprint(settings)}<h1>{title}</h1><h2>{e(proposal['title'])}</h2>
<p>{e(proposal.get('event_date'))} {e(proposal.get('location_name'))}</p></header>
{''.join(details)}{reference_images(proposal['entity_id'], images)}</main>""")


def render(proposal, contract, sections, items, settings, *, images=(), sample=False):
    def e(value):
        return escape(str(value if value is not None else ""))

    customer = contract.get("customer") or {}
    contact = print_contacts.profile_contact(customer.get("name"), customer.get("company"), customer.get("address"),
                                             email=customer.get("email"), phone=customer.get("phone"))
    reference = ("Sample layout" if sample else f"POS-{abs(proposal['entity_id'])}"
                 if proposal["source"] == "clone" else str(proposal["entity_id"]))
    scope = []
    for name, lines in grouped_items(sections, items):
        rows = "".join(f"<tr><td>{e(item['name'])}"
                       + (f'<div class="lines item-description">{e(item["description"])}</div>' if item.get("description") else "")
                       + f"</td><td>{e(item['qty'])}</td>"
                       f"<td>{money(item['price'])}</td><td>{money(item['row_total'])}</td></tr>" for item in lines)
        scope.append(f'<h3>{e(name)}</h3><table><thead><tr><th>Description</th><th>Qty</th><th>Unit price</th>'
                     f'<th>Amount</th></tr></thead><tbody>{rows}</tbody></table>')
    total, paid = financials.cents(proposal.get("grand_total")), financials.cents(proposal.get("total_paid_amount"))
    balance = (total - paid) / 100 if total is not None and paid is not None else None
    # Imported labor is a pricing setting, not a dollar amount to add to the quote.
    reviewed = contract.get("reviewed_pricing")
    charges = [(item["label"], item["amount_cents"] / 100) for item in fees(contract)]
    if not reviewed and proposal["source"] != "floranext":
        charges.append(("Labor", proposal.get("labor")))
    amounts = "".join(f"<div><dt>{e(label)}</dt><dd>{amount}</dd></div>" for label, value in (
        ("Subtotal", proposal.get("subtotal")), *charges, ("Tax", proposal.get("tax_amount")),
        ("Total", proposal.get("grand_total")), ("Payments applied", proposal.get("total_paid_amount")),
        ("Balance", balance)) if (amount := money(value)))
    terms = e(contract.get("terms"))
    fee = contract.get("cancellation_fee_cents")
    late_fee = (f"<p>Cancellations fewer than {contract['cancellation_notice_days']} days before the event incur a "
                f"late cancellation fee of {money(fee / 100)}.</p>" if fee else "")
    deposit = contract.get("deposit")
    deposit_section = ""
    if deposit:
        heading = DEPOSIT_LABELS[deposit["kind"]]
        due_date = f'<div><dt>Due date</dt><dd>{e(deposit["due_date"])}</dd></div>' if deposit["due_date"] else ""
        treatment = "Applied toward the proposal total when paid." if deposit.get("apply_to_total") else "Payable separately from the proposal total."
        conditions = f'<p class="lines">{e(deposit["conditions"])}</p>' if deposit["conditions"] else ""
        deposit_section = f"""<section class="proposal-deposit"><h3>{heading}</h3>
<dl><div><dt>Requested amount</dt><dd>{money(deposit['amount_cents'] / 100)}</dd></div>{due_date}</dl>
<p>{treatment}</p>{conditions}</section>"""
    intro = e(contract.get("introduction"))
    details = e(proposal.get("instructions")) if proposal["source"] == "clone" else ""
    layout = contract.get("layout") if contract.get("layout") in LAYOUTS else "event"
    cover = f"""<section class="proposal-cover"><div><p>{'Sample wedding proposal' if sample else 'Proposal for'}</p>
<h1>{e(proposal['title'])}</h1><h2>{e(customer.get('name'))}</h2><p>{e(proposal.get('event_date'))}</p></div>
<footer>{shop_branding.imprint(settings)}</footer></section>""" if layout == "wedding" else ""
    return print_document(f"{proposal['title']} · Event contract", f"""
<main class="contract client-copy {layout}">{cover}<header><div class="imprint">{shop_branding.imprint(settings)}</div>
  <div class="proposal-title"><p class="proposal-reference">{e(contract.get('name'))} · {e(reference)}</p>
  <h1>{e(contract.get('heading'))}</h1><h2>{e(proposal['title'])}</h2></div></header>
<div class="event-info"><section><h3>Prepared for</h3><address class="contact-address">{contact.html(include_channels=True)}</address></section>
<section><h3>Event details</h3><div>{e(proposal.get('event_date'))}</div><div>{e(proposal.get('location_name'))}</div></section></div>
{f'<p class="lines">{intro}</p>' if intro else ''}
{f'<section><h3>Event details</h3><p class="lines">{details}</p></section>' if details else ''}
{''.join(scope)}<dl class="amounts">{amounts}</dl>
{deposit_section}
{f'<section><h3>Contract terms</h3><div class="lines">{terms}</div>{late_fee}</section>' if terms or late_fee else ''}
<div class="signatures"><div>Customer signature / date</div><div>Shop representative / date</div></div>
{reference_images(proposal['entity_id'], images)}
</main>""")
