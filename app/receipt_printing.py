"""Format and dispatch ESC/POS receipts from the POS host."""

from dataclasses import dataclass
from html import escape
from io import BytesIO
from ipaddress import IPv4Address, IPv4Network
import re
import socket
import subprocess
from textwrap import wrap

from PIL import Image, ImageOps, UnidentifiedImageError

if __package__:
    from .financials import cents
    from . import local_time, order_intake, print_contacts, shop_branding
else:
    from financials import cents
    import local_time
    import print_contacts
    import order_intake
    import shop_branding


SETTINGS = {
    "receipt_mode": ("disabled", "Connection", "text"),
    "receipt_address": ("", "Printer LAN IPv4 address", "text"),
    "receipt_queue": ("", "CUPS queue name", "text"),
    "receipt_width": ("80", "Paper width", "text"),
    "receipt_drawer": ("off", "Cash drawer connector", "text"),
    "receipt_cut": ("0", "Cut paper after printing", "bool"),
}
LAN_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
DRAWER_PINS = {"pin2": 0, "pin5": 1}
PAYMENT_LABELS = {"cash": "Cash", "credit_card": "Credit card", "debit_card": "Debit card",
                  "prepaid_card": "Prepaid card", "card": "Card", "check": "Check"}
POSTED_KINDS = {"Invoice", "Credit", "Account payment"}
PORT = 9100
TIMEOUT = 5


@dataclass(frozen=True)
class Printer:
    mode: str
    address: str
    queue: str
    columns: int
    drawer: str
    cut: bool


def configuration(settings):
    values = {key: str(settings.get(key, default)).strip() for key, (default, _, _) in SETTINGS.items()}
    mode = values["receipt_mode"]
    address = values["receipt_address"]
    queue = values["receipt_queue"]
    width = values["receipt_width"]
    drawer = values["receipt_drawer"]
    cut = values["receipt_cut"]
    if mode not in {"disabled", "network", "cups"}:
        raise ValueError("Choose a supported receipt printer connection.")
    if width not in {"58", "80"}:
        raise ValueError("Choose 58 mm or 80 mm receipt paper.")
    if drawer not in {"off", *DRAWER_PINS} or cut not in {"0", "1"}:
        raise ValueError("Choose valid drawer and cutter settings.")
    if mode == "network":
        try:
            ip = IPv4Address(address)
        except ValueError:
            raise ValueError("Enter the printer's private LAN IPv4 address.") from None
        if not any(ip in network for network in LAN_NETWORKS):
            raise ValueError("Enter the printer's private LAN IPv4 address.")
    if mode == "cups" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", queue):
        raise ValueError("Enter the CUPS queue name from the POS host.")
    return Printer(mode, address, queue, 32 if width == "58" else 42, drawer, cut == "1")


def enabled(settings):
    try:
        return configuration(settings).mode != "disabled"
    except ValueError:
        return False


def money(value):
    amount = cents(value)
    if amount is None:
        return ""
    dollars, pennies = divmod(abs(amount), 100)
    return f"{'-' if amount < 0 else ''}${dollars:,}.{pennies:02d}"


def printable(value):
    # Prevent fields copied from orders or settings from becoming printer commands.
    return "".join(c if c.isprintable() else " " for c in str(value or ""))


def review_code(settings):
    """Render locally, including a quiet zone, without external image services."""
    url = settings.get("review_qr_url")
    if not url:
        return b""
    import segno
    buf = BytesIO()
    segno.make_qr(url, error="m").save(buf, kind="png", scale=4, border=4)
    return buf.getvalue()


def qr_commands(settings):
    code = review_code(settings)
    if not code:
        return b""
    with Image.open(BytesIO(code)) as image:
        bitmap = ImageOps.invert(image.convert("L")).convert("1")
        size = ((bitmap.width + 7) // 8).to_bytes(2, "little") + bitmap.height.to_bytes(2, "little")
        return (b"\x1ba\x01Share your experience on Google\n\x1dv0\x00" + size +
                bitmap.tobytes() + b"\n\n\n\x1ba\x00")


def split_lines(order):
    if order.get("payment_method") == "split":
        for p in order.get("payments", ()):
            label = p["method_label"]
            if p.get("check_number"):
                label += " #" + p["check_number"]
            yield label, p["amount"]


def browser_receipt(settings, *, order=None, activity=None):
    def e(value):
        return escape(str(value if value is not None else ""))

    if activity is not None:
        title = "House account payment record"
        name, day = activity["customer_name"], activity["payment_date"]
        reference = activity["increment_id"]
        items = ""
        method = activity["method"]
        if activity.get("check_number"):
            method += " · Check # " + activity["check_number"]
        amounts = [("Amount applied to this invoice", activity["amount_cents"] / 100)]
    else:
        finance = order["financial"]
        title = "Payment receipt" if (cents(finance["paid"]) or 0) > 0 else "Order summary"
        name, day = order.get("customer_name"), finance["business_date"]
        reference = order["increment_id"]
        method = PAYMENT_LABELS.get(str(order.get("payment_method") or "").casefold(),
                                    order.get("payment_method_print") or order.get("payment_method"))
        items = ""
        if finance["kind"] == "Account payment":
            day = local_time.timestamp_label(order.get("created_at"), settings.get("time_zone", local_time.DEFAULT_ZONE)) or day
            amounts = [("Total payment", finance["paid"])]
        else:
            rows = []
            for item in order["items"]:
                if item.get("voided"):
                    continue
                rows.append(f"<tr><td>{e(item.get('name'))}</td><td>{(f"{item['qty']:g}" if isinstance(item.get("qty"), (int, float)) else e(item.get("qty")))}</td>"
                            f"<td>{money(item.get('row_total'))}</td></tr>")
            if rows:
                items = ('<table class="receipt-items"><thead><tr><th>Product</th><th>Qty</th><th>Amount</th></tr></thead>'
                         f"<tbody>{''.join(rows)}</tbody></table>")
            amounts = [("Subtotal", order.get("subtotal")), ("Discount", order.get("pos_discount")),
                       ("Delivery", order.get("delivery_charge")), ("Wire out fee", order.get("wire_out_fee")),
                       ("Credit card fee", order.get("cc_fee")), ("Tax", finance["tax"]), ("Tip", order.get("tips")),
                       ("Total", finance["invoice_total"]), ("Payments at checkout", finance["paid"]),
                       ("Money returned", finance["refund"]),
                       ("Account payments (net)", finance.get("collections") or None),
                       ("Balance adjustments", finance.get("written_off") or None), ("Balance due", finance["due"])]
    identity = print_contacts.profile_contact(name, order.get("billing_company") if order else None, None)
    info = f"<p>{e(day)}<br>Order #{e(reference)}"
    if identity.postal:
        info += f"<br>{identity.html()}"
    info += "</p>"
    if order and order.get("delivery_date") and finance["kind"] != "Account payment":
        if order_intake.is_pickup(order):
            info += f"<p>Pickup: {e(order_intake.pickup_schedule(order))}</p>"
        else:
            info += f"<p>Delivery on {e(finance.get('delivery_date'))}</p>"
    if order and finance.get("house_account_due_date"):
        info += f'<p>Billed to house account · Net 30<br>Due {e(finance["house_account_due_date"])}</p>'
    if order and order.get("order_type") and finance["kind"] != "Account payment":
        info = f"<p>{e(order['order_type'])}</p>" + info
    totals = "".join(f"<tr><th>{label}</th><td>{value}</td></tr>" for label, amount in amounts if (value := money(amount)))
    if order and order.get("store_credit_issued"):
        credit = order["store_credit_issued"]
        info += f"<p><strong>Store credit issued {money(credit)}</strong></p>"
        if not order.get("account_payment"):
            info += f"<p>Total received {money((finance.get('paid') or 0) + credit)}</p>"
    if order and order.get("check_number"):
        info += f"<p>Check # {e(order['check_number'])}</p>"
    if order and order.get('cash_received_cents') is not None:
        info += f"<p>Cash received {money(order['cash_received_cents']/100)}</p><p><strong>Change {money(order['cash_change_cents']/100)}</strong></p>"
    width = settings.get("receipt_width")
    width = width if width in {"58", "80"} else "80"
    footer = f"<p>Paid by {e(method)}</p>" if method and (activity is not None or (cents(finance["paid"]) or 0) > 0) else ""
    if order:
        if order.get("payment_method") == "split":
            footer += "".join(f"<p>{e(label)} · {money(value)}</p>" for label,value in split_lines(order))
        else:
            footer += "".join(f"<p>{e(label)}</p>" for label in order.get("card_labels", ()))
        if code := review_code(settings):
            from base64 import b64encode
            footer += ('<p>Share your experience on Google<br><img alt="Review QR code" width="140" '
                       f'src="data:image/png;base64,{b64encode(code).decode()}"></p>')
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title><style>
@page {{margin: 3mm}} * {{box-sizing:border-box}}
body {{margin:0; padding:3mm; width:100%; max-width:{width}mm; font:10pt/1.3 Arial,sans-serif; color:#111; overflow-wrap:anywhere}}
header, h1, p, footer {{text-align:center}} h1 {{font-size:11pt}} .shop-name {{font-weight:bold}}
.shop-logo {{max-width:85%;max-height:21mm;object-fit:contain}} button {{margin-bottom:3mm}}
table {{width:100%;border-collapse:collapse;margin:3mm 0}}
.receipt-items {{table-layout:fixed}} .receipt-items th:first-child {{width:60%}}
.receipt-items th:nth-child(2),.receipt-items td:nth-child(2) {{width:13%;white-space:nowrap;text-align:center}}
.receipt-items th:last-child {{width:27%}} td, th {{padding:.5mm;text-align:left;vertical-align:top}}
td:last-child,th:last-child {{text-align:right;white-space:nowrap}} thead, .amounts {{border-top:1px dashed #555}}
.amounts th {{font-weight:normal}} tr {{break-inside:avoid}} @media print {{button {{display:none}}}}
</style></head><body><button class="print-toolbar" type="button" onclick="window.print()">Print / Save as PDF</button>
<header>{shop_branding.imprint(settings)}</header><main><h1>{title}</h1>{info}{items}
<table class="amounts"><tbody>{totals}</tbody></table>{footer}</main>
<footer>Thank you for shopping at<br>{shop_branding.shop_name(settings)}</footer></body></html>"""


def logo_commands(logo, columns):
    if not logo:
        return b""
    try:
        with Image.open(BytesIO(logo)) as source:
            if source.width * source.height > 4_000_000:
                return b""
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return b""
    image.thumbnail((320 if columns == 42 else 256, 112), Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", (image.width, image.height), "white")
    canvas.alpha_composite(image)
    bitmap = ImageOps.invert(canvas.convert("L")).point(lambda value: 255 if value > 110 else 0, "1")
    if not bitmap.getbbox():
        return b""
    width_bytes = (bitmap.width + 7) // 8
    size = width_bytes.to_bytes(2, "little") + bitmap.height.to_bytes(2, "little")
    return b"\x1ba\x01\x1dv0\x00" + size + bitmap.tobytes() + b"\n\x1ba\x00"


def format_receipt(printer, settings, order=None, *, copy=False, cash_drawer=False, logo=None):
    width = printer.columns
    lines = []

    def add(text, *, center=False):
        for line in wrap(printable(text), width):
            lines.append(line.center(width).rstrip() if center else line)

    def amount_line(label, value):
        amount = money(value)
        if not amount:
            return
        if len(label) + len(amount) < width:
            lines.append(label + amount.rjust(width - len(label)))
        else:
            add(label)
            add(amount)

    address = "\n".join(print_contacts.lines(settings.get("shop_addr1"), settings.get("shop_addr2")))
    for line in print_contacts.lines(settings.get("shop_name") or "Flower Shop POS",
                                     *print_contacts.postal_lines(address), settings.get("shop_phone")):
        add(line, center=True)
    lines.append("-" * width)
    if order is None:
        add("TEST RECEIPT", center=True)
        add(f"Paper width check ({width} columns)", center=True)
        lines.append("0123456789" * (width // 10) + "0123456789"[:width % 10])
    elif order.get("account_payment"):
        payment = order["account_payment"]
        add("HOUSE-ACCOUNT PAYMENT", center=True)
        add(f"Payment #{order['collection_id']}")
        add(local_time.timestamp_label(order.get("created_at"), settings.get("time_zone", local_time.DEFAULT_ZONE)))
        add(payment["name"])
        for row in payment["allocations"]:
            amount_line(f"Invoice {row['increment_id']}", row["cents"] / 100)
        amount_line("Applied to account", payment.get("applied_cents", payment["cents"]) / 100)
        if payment["fee_cents"]:
            amount_line("Credit-card fee", payment["fee_cents"] / 100)
        if payment["fee_tax_cents"]:
            amount_line("Tax on card fee", payment["fee_tax_cents"] / 100)
        amount_line("Total paid", payment["total_cents"] / 100)
        amount_line("Account balance", payment["balance_cents"] / 100)
        method = order.get("payment_method_print") or PAYMENT_LABELS.get(order["payment_method"], order["payment_method"])
        add(f"Payment method: {method}")
    else:
        finance = order["financial"]
        title = "PAYMENT RECEIPT" if (cents(finance["paid"]) or 0) > 0 else "ORDER SUMMARY"
        add(f"{title} COPY" if copy else title, center=True)
        add(f"Order {order['increment_id']}")
        add(finance.get("business_date"))
        if order_intake.is_pickup(order):
            add("Pickup: " + order_intake.pickup_schedule(order).replace(" · ", " "))
        buyer = print_contacts.profile_contact(order.get("customer_name"), order.get("billing_company"), None)
        for line in buyer.postal:
            add(line)
        lines.append("-" * width)
        for item in order["items"]:
            if item.get("voided"):
                continue
            name = item["name"] or "Item"
            if item.get("variant"):
                name += f" ({item['variant']})"
            qty = item.get("qty")
            add(f"{qty:g} x {name}" if isinstance(qty, (int, float)) else name)
            amount_line("", item.get("subtotal"))
        lines.append("-" * width)
        for label, value in (
            ("Subtotal", order.get("subtotal")), ("Discount", order.get("pos_discount")),
            ("Delivery", order.get("delivery_charge")), ("Wire out fee", order.get("wire_out_fee")),
            ("Credit-card fee", order.get("cc_fee")), ("Tax", finance["tax"]), ("Tip", order.get("tips")),
            ("Total", finance["invoice_total"]), ("Recorded paid", finance["paid"]),
            ("Recorded refund", finance["refund"]), ("Balance due", finance["due"]),
        ):
            amount_line(label, value)
        if finance.get("house_account_due_date"):
            add("Billed to house account (Net 30)")
            add(f'Due {finance["house_account_due_date"]}')
        if finance["paid"] is None:
            add("Recorded paid: unknown")
        elif finance["paid"] > 0:
            method = order.get("payment_method_print") or PAYMENT_LABELS.get(str(order.get("payment_method") or "").casefold())
            if method:
                add(f"Payment method: {method}")
    if order is not None and order.get("store_credit_issued"):
        amount_line("Store credit issued", order["store_credit_issued"])
        if not order.get("account_payment"):
            amount_line("Total received", (order["financial"].get("paid") or 0) + order["store_credit_issued"])
    if order is not None:
        if order.get("payment_method") == "split":
            for label,value in split_lines(order):
                amount_line(label,value)
        else:
            for label in order.get("card_labels", ()):
                add(label)
    if order is not None and order.get("check_number"):
        add(f"Check # {order['check_number']}")
    if order is not None and order.get('cash_received_cents') is not None:
        amount_line('Cash received', order['cash_received_cents']/100)
        amount_line('Change', order['cash_change_cents']/100)
    lines.append("-" * width)
    add("Thank you", center=True)
    payload = b"\x1b@\x1bt\x00" + logo_commands(logo, width) + ("\n".join(lines) + "\n\n\n\n").encode("cp437", "replace")
    if order:
        payload += qr_commands(settings)
    if printer.cut:
        payload += b"\x1d\x56\x42\x03"
    if cash_drawer and not copy and order is not None and printer.drawer in DRAWER_PINS:
        # ESC p: 100 ms on and 500 ms off. Print and pulse in one job.
        payload += bytes((0x1B, 0x70, DRAWER_PINS[printer.drawer], 50, 250))
    return payload


class PrinterError(Exception):
    def __init__(self, message, *, uncertain=False):
        super().__init__(message)
        self.uncertain = uncertain


def send(printer, payload):
    if printer.mode == "network":
        try:
            connection = socket.create_connection((printer.address, PORT), timeout=TIMEOUT)
        except OSError as exc:
            raise PrinterError("Could not connect to the receipt printer. Check the printer and retry.") from exc
        with connection:
            try:
                connection.sendall(payload)
            except OSError as exc:
                raise PrinterError("Printer delivery is uncertain. Check the printer before printing a copy.",
                                   uncertain=True) from exc
    elif printer.mode == "cups":
        try:
            subprocess.run(
                ["lp", "-d", printer.queue, "-o", "raw", "-o", "job-sheets=none", "-t", "POS receipt", "-"],
                input=payload, capture_output=True, check=True, timeout=TIMEOUT,
            )
        except OSError as exc:
            raise PrinterError("Could not start CUPS printing on the POS host.") from exc
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise PrinterError("CUPS delivery is uncertain. Check the print queue before printing a copy.",
                               uncertain=True) from exc
    else:
        raise PrinterError("Enable a receipt printer in Settings.")


def create_intent(con, eid):
    con.execute("""CREATE TABLE IF NOT EXISTS receipt_dispatches (
        entity_id INTEGER PRIMARY KEY REFERENCES orders(entity_id),
        status TEXT NOT NULL CHECK (status IN ('pending','sending','sent','uncertain'))
    )""")
    con.execute("INSERT INTO receipt_dispatches(entity_id,status) VALUES (?, 'pending')", (eid,))


def status(con, eid):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_dispatches'").fetchone():
        return None
    row = con.execute("SELECT status FROM receipt_dispatches WHERE entity_id=?", (eid,)).fetchone()
    return row[0] if row else None
