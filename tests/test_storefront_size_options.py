"""The purchase form must offer each distinct standard price once."""
import unittest
from html.parser import HTMLParser

from app.storefront_pages import shop_action


class Options(HTMLParser):
    def __init__(self):
        super().__init__()
        self.options = []

    def handle_starttag(self, tag, attrs):
        if tag == "option":
            self.options.append(dict(attrs))


class StorefrontSizeOptionsTest(unittest.TestCase):
    def render_options(self, sizes, base=21900):
        item = {"availability": "available", "order_url": "", "price_cents": base,
                "sizes": sizes, "slug": "cross", "title": "Cross"}
        parser = Options()
        parser.feed(shop_action({"order_url": "", "phone": "", "email": ""}, item, False))
        return parser.options

    def test_explicit_standard_at_base_price_is_not_duplicated(self):
        options = self.render_options([{"name": "Standard", "price": "219.00"},
                                       {"name": "Deluxe", "price": "269.00"}])
        self.assertEqual([(o["value"], o["data-cents"]) for o in options], [("0", "21900"), ("1", "26900")])

    def test_implicit_standard_is_retained_for_upgrades_or_no_sizes(self):
        for sizes in ([], [{"name": "Deluxe", "price": "269.00"}]):
            self.assertEqual(self.render_options(sizes)[0]["value"], "-1")

    def test_named_base_option_is_not_mislabeled_standard(self):
        options = self.render_options([{"name": "Petite", "price": "219.00"},
                                       {"name": "Standard", "price": "239.00"}])
        self.assertEqual([(o["value"], o["data-variant"], o["data-cents"]) for o in options],
                         [("0", "Petite", "21900"), ("1", "Standard", "23900")])

    def test_different_price_standard_does_not_hide_base(self):
        self.assertEqual(len(self.render_options([{"name": "Standard", "price": "250.00"}])), 2)


if __name__ == "__main__":
    unittest.main()
