import unittest
from decimal import Decimal

from app import order_pricing as pricing


class OrderPricingTest(unittest.TestCase):
    def quote(self, **overrides):
        values = {
            "items": [{"name": "Sample arrangement", "price": "100.00"}],
            "tax_rate": Decimal("7"),
            "tax_delivery": False,
            "delivery": Decimal("10.00"),
            "wire_fee": pricing.ZERO,
            "tips": pricing.ZERO,
            "order_discount": pricing.ZERO,
            "payment": None,
            "credit_fee_rate": Decimal("2.50"),
        }
        return pricing.price_order(**{**values, **overrides})

    def test_delivery_uses_shop_rate_without_changing_product_tax(self):
        args = {"tax_rate": Decimal("7.25"), "wire_fee": Decimal("5.00")}
        off = self.quote(**args)
        on = self.quote(**args, tax_delivery=True)
        self.assertEqual(off.lines[0].tax, Decimal("7.25"))
        self.assertEqual(on.lines[0].tax, off.lines[0].tax)
        self.assertEqual(off.delivery_tax, pricing.ZERO)
        self.assertEqual(on.delivery_tax, Decimal("0.73"))
        self.assertEqual(on.tax - off.tax, Decimal("0.73"))
        self.assertEqual(on.total - off.total, Decimal("0.73"))

    def test_credit_payment_adds_fee_and_tax(self):
        order = self.quote(tax_delivery=True, payment={"method": "credit_card", "amount": "117.70"})
        self.assertEqual(order.before_credit_fee, Decimal("117.70"))
        self.assertEqual(order.credit_fee, Decimal("2.94"))
        self.assertEqual(order.tax, Decimal("7.91"))
        self.assertEqual(order.total, Decimal("120.85"))
        self.assertEqual(order.payment_total, order.total)

    def test_fee_tax_can_be_disabled_without_disabling_fee_or_delivery_and_product_tax(self):
        on=self.quote(tax_delivery=True,payment={"method":"credit_card","amount":"117.70"})
        off=self.quote(tax_delivery=True,tax_credit_card_fee=False,payment={"method":"credit_card","amount":"117.70"})
        self.assertEqual(off.credit_fee,on.credit_fee)
        self.assertEqual(off.lines,on.lines)
        self.assertEqual(off.delivery_tax,on.delivery_tax)
        self.assertEqual((off.tax,off.total,off.payment_total),(Decimal('7.70'),Decimal('120.64'),Decimal('120.64')))
        self.assertTrue(pricing.configured_credit_fee_tax({}))
        self.assertFalse(pricing.configured_credit_fee_tax({'tax_credit_card_fee':'0'}))

    def test_partial_card_payment_can_keep_untaxed_fee(self):
        off=self.quote(tax_credit_card_fee=False,payment={"method":"credit_card","amount":"50"})
        self.assertEqual((off.credit_fee,off.tax,off.payment_total,off.total),
                         (Decimal('1.25'),Decimal('7.00'),Decimal('51.25'),Decimal('118.25')))

    def test_partial_credit_payment_uses_amount_on_card(self):
        order = self.quote(tax_delivery=True, payment={"method": "credit_card", "amount": "50.00"})
        self.assertEqual(order.credit_fee, Decimal("1.25"))
        self.assertEqual(order.payment_total, Decimal("51.34"))
        self.assertEqual(order.total, Decimal("119.04"))

    def test_other_payment_methods_and_unpaid_orders_have_no_fee(self):
        payments = [None, {"method": "credit_card"}]
        for method in ("cash", "debit_card", "prepaid_card", "card", "FSN", "recorded"):
            payments.append({"method": method, "amount": "50"})
        for payment in payments:
            with self.subTest(payment=payment):
                order = self.quote(payment=payment)
                self.assertEqual(order.credit_fee, pricing.ZERO)
                self.assertEqual(order.total, Decimal("117.00"))

    def test_fee_can_be_disabled_and_does_not_round_above_the_rate(self):
        tender = {"method": "credit_card", "amount": "117"}
        off = self.quote(payment=tender, credit_fee_rate=pricing.ZERO)
        self.assertEqual(off.payment_total, Decimal("117.00"))
        tiny_payment = self.quote(payment={"method": "credit_card", "amount": "0.20"})
        self.assertEqual(tiny_payment.credit_fee, pricing.ZERO)

    def test_line_discount_reduces_merchandise_and_tax(self):
        order = self.quote(items=[{"name": "Sample arrangement", "price": "100.00", "discount": "10"}])
        self.assertEqual(order.discount, Decimal("10.00"))
        self.assertEqual(order.lines[0].net, Decimal("90.00"))
        self.assertEqual(order.tax, Decimal("6.30"))
        self.assertEqual(order.total, Decimal("106.30"))

    def test_settings_reject_bad_values(self):
        self.assertEqual(pricing.checkbox("on"), "1")
        self.assertEqual(pricing.checkbox(False), "0")
        for value in ("3.01", "2.505", "-0.01", "NaN"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                pricing.rate(value, "Credit-card fee", pricing.MAX_CREDIT_FEE_RATE, pricing.CENT)


if __name__ == "__main__":
    unittest.main()
