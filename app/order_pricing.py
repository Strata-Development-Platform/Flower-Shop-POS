"""Calculate new-order prices in cents before writing to SQLite."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100")
MAX_CREDIT_FEE_RATE = Decimal("3.00")
TRUE_VALUES = {"1", "true", "on", "yes"}
FALSE_VALUES = {"0", "false", "off", "no", ""}


def _number(value, label):
    try:
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ValueError(f"{label} must be a number.") from None
    if not number.is_finite() or number < ZERO:
        raise ValueError(f"{label} must be a non-negative number.")
    return number


def cents(number, rounding=ROUND_HALF_UP):
    return number.quantize(CENT, rounding=rounding)


def amount(value, label):
    if value is None or value == "":
        return ZERO
    if isinstance(value, str):
        value = value.strip().lstrip("$").replace(",", "")
    return cents(_number(value, label))


def rate(value, label, maximum=HUNDRED, precision=Decimal("0.000001")):
    number = _number(value, label)
    if number > maximum:
        raise ValueError(f"{label} must be between 0 and {maximum:g}%.")
    rounded = number.quantize(precision)
    if number != rounded:
        raise ValueError(f"{label} has too many decimal places.")
    return rounded.normalize()


def checkbox(value):
    normalized = str(value).strip().lower()
    if normalized in TRUE_VALUES:
        return "1"
    if normalized in FALSE_VALUES:
        return "0"
    raise ValueError("A toggle must be on or off.")


def wire_service_fee_setting(value):
    fee = _number(value, "Wire service fee")
    try:
        rounded = cents(fee)
    except InvalidOperation:
        raise ValueError("Wire service fee is too large.") from None
    if rounded != fee:
        raise ValueError("Wire service fee must be in whole cents.")
    return format(rounded, "f")


def configured_credit_fee_rate(settings):
    if str(settings.get("credit_card_fee_enabled", "0")).strip().lower() in TRUE_VALUES:
        return rate(settings.get("credit_card_fee_rate", "0"), "Credit-card fee", MAX_CREDIT_FEE_RATE, CENT)
    return ZERO


def configured_credit_fee_tax(settings):
    return str(settings.get("tax_credit_card_fee", "1")).strip().lower() in TRUE_VALUES


def credit_card_fee(amount, fee_rate):
    return cents(amount * fee_rate / HUNDRED, ROUND_DOWN)


@dataclass(frozen=True)
class LinePrice:
    line_no: int
    quantity: Decimal
    price: Decimal
    subtotal: Decimal
    discount: Decimal
    tax: Decimal

    @property
    def net(self):
        return self.subtotal - self.discount

    @property
    def total(self):
        return self.net + self.tax


@dataclass(frozen=True)
class OrderPrice:
    lines: list[LinePrice]
    subtotal: Decimal
    discount: Decimal
    delivery: Decimal
    delivery_tax: Decimal
    wire_fee: Decimal
    tips: Decimal
    credit_fee: Decimal
    credit_fee_rate: Decimal
    tax_rate: Decimal
    tax: Decimal
    before_credit_fee: Decimal
    total: Decimal
    payment_total: Decimal | None
    tax_exempt_id: str | None = None


def sale_discount_value(spec):
    if not isinstance(spec, dict) or set(spec) != {"mode", "value"} or spec["mode"] not in ("amount", "percent"):
        raise ValueError("Choose a dollar or percentage discount.")
    value = amount(spec["value"], "Order discount")
    if spec["mode"] == "percent" and value > HUNDRED:
        raise ValueError("Percentage discount must not exceed 100%.")
    return value


def price_order(items, *, tax_rate, tax_delivery, delivery, wire_fee, tips,
                order_discount, payment, credit_fee_rate, tax_credit_card_fee=True, allow_overpayment=False,
                sale_discount=None, tax_exempt_id=None):
    def tax_on(value):
        return cents(value * tax_rate / HUNDRED)

    lines = []
    for line_no, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"Item {line_no} must be an object.")
        if not str(item.get("name") or "").strip():
            continue
        quantity = amount(item.get("qty", 1), f"Quantity on item {line_no}")
        price = amount(item.get("price"), f"Price on item {line_no}")
        discount = amount(item.get("discount"), f"Discount on item {line_no}")
        subtotal = cents(quantity * price)
        if discount > subtotal:
            raise ValueError(f"Discount on item {line_no} exceeds its subtotal.")
        lines.append(LinePrice(line_no, quantity, price, subtotal, discount,
                               tax_on(subtotal - discount)))

    # New checkout-wide discounts reduce merchandise before sales tax.
    # Allocate cents across the remaining line balances without rounding drift.
    if sale_discount is not None:
        value = sale_discount_value(sale_discount)
        merchandise_base = sum((line.net for line in lines), ZERO)
        extra = cents(merchandise_base * value / HUNDRED) if sale_discount["mode"] == "percent" else value
        if order_discount:
            raise ValueError("Choose only one order discount.")
        if extra > merchandise_base:
            raise ValueError("Order discount cannot exceed the merchandise balance.")
        if extra:
            allocated, cumulative = ZERO, ZERO
            adjusted = []
            for line in lines:
                cumulative += line.net
                next_total = cents(extra * cumulative / merchandise_base)
                discount = line.discount + next_total - allocated
                adjusted.append(LinePrice(line.line_no, line.quantity, line.price, line.subtotal,
                                          discount, tax_on(line.subtotal - discount)))
                allocated = next_total
            lines = adjusted

    subtotal = sum((line.subtotal for line in lines), ZERO)
    merchandise = sum((line.net for line in lines), ZERO)
    delivery_tax = tax_on(delivery) if tax_delivery else ZERO
    taxable_charges = merchandise + wire_fee + (delivery if tax_delivery else ZERO)
    tax_before_credit = sum((line.tax for line in lines), ZERO) + delivery_tax + tax_on(wire_fee)
    before_credit_fee = merchandise + delivery + wire_fee + tips + tax_before_credit - order_discount
    if before_credit_fee < ZERO:
        raise ValueError("Order discount exceeds the total before fees.")

    paid = None
    credit_fee = credit_fee_tax = ZERO
    if payment is not None:
        if not isinstance(payment, dict):
            raise ValueError("Payment must be an object.")
        method = payment.get("method")
        if method is not None and not isinstance(method, str):
            raise ValueError("Payment method must be text.")
        value = payment.get("amount")
        if value is not None and value != "":
            paid = amount(value, "Payment amount")
            if method == "credit_card":
                if paid > before_credit_fee and not allow_overpayment:
                    raise ValueError("Credit card amount exceeds the order total before the fee.")
                credit_fee = credit_card_fee(paid, credit_fee_rate)
                if tax_credit_card_fee and taxable_charges > ZERO:
                    credit_fee_tax = tax_on(credit_fee)
                paid += credit_fee + credit_fee_tax

    return OrderPrice(
        lines=lines,
        subtotal=subtotal,
        discount=subtotal - merchandise + order_discount,
        delivery=delivery,
        delivery_tax=delivery_tax,
        wire_fee=wire_fee,
        tips=tips,
        credit_fee=credit_fee,
        credit_fee_rate=credit_fee_rate,
        tax_rate=tax_rate,
        tax=tax_before_credit + credit_fee_tax,
        before_credit_fee=before_credit_fee,
        total=before_credit_fee + credit_fee + credit_fee_tax,
        payment_total=paid,
        tax_exempt_id=tax_exempt_id,
    )
