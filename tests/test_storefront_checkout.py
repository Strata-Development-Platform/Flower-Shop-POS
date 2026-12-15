"""Checkout extras must remain purchasable, published products with safe photos."""
from html.parser import HTMLParser
import json
import unittest

from app import storefront_orders, storefront_pages


class CheckoutMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms = []
        self.tags = []
        self.images = []
        self.photo_json = ""
        self.form = None
        self.select = None
        self.in_photos = False
        self.nested_forms = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if tag == "form":
            self.nested_forms |= self.form is not None
            self.form = {"attrs": attrs, "options": [], "inputs": []}
            self.forms.append(self.form)
        elif tag == "select":
            self.select = attrs.get("name")
        elif tag == "option" and self.form is not None and self.select == "size":
            self.form["options"].append(attrs)
        elif tag == "input" and self.form is not None:
            self.form["inputs"].append(attrs)
        elif tag == "img":
            self.images.append(attrs)
        elif tag == "script":
            self.in_photos = "data-checkout-product-images" in attrs

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        elif tag == "select":
            self.select = None
        elif tag == "script":
            self.in_photos = False

    def handle_data(self, value):
        if self.in_photos:
            self.photo_json += value

    @property
    def addons(self):
        return {form["attrs"]["data-product"]: form for form in self.forms
                if "data-checkout-addon" in form["attrs"]}


def product(slug, **changes):
    return {"slug": slug, "title": slug.replace("-", " ").title(), "sku": slug.upper(),
            "availability": "available", "order_url": "", "price_cents": 500,
            "sizes": [], "photo": "", "photo_alt": "", "collection": "",
            "additional_collections": "", "addon_products": [], "checkout_addon": False, **changes}


def checkout(products, collections=(), **extra):
    data = {"shop": {"name": "Flowers", "phone": "8045550101"}, "locations": [],
            "products": products, "collections": list(collections), **extra}
    html = storefront_pages.checkout_view(data, "/checkout/")
    return data, html, CheckoutMarkup(html)


class StorefrontCheckoutTest(unittest.TestCase):
    def test_category_names_and_slugs_cannot_select_unchecked_products(self):
        for name in ("Website Addons", "Website Add-ons", "WEBSITE ADD ONS", "Website Add-On",
                     "Add-ons", "Addons", "Add on"):
            with self.subTest(name=name):
                _, _, page = checkout([product("balloon", category_ids=["extras"])],
                                     [{"id": "extras", "name": name, "slug": "extra-gifts"}])
                self.assertEqual(list(page.addons), [])
        _, _, page = checkout([product("balloon", category_ids=["extras"])],
                             [{"id": "extras", "name": "Finishing touches", "slug": "website-add-ons"}])
        self.assertEqual(list(page.addons), [])

    def test_category_ancestry_cannot_select_products_without_a_checked_flag(self):
        groups = [{"id": "extras", "name": "Website Addons", "slug": "website-addons"},
                  {"id": "gifts", "name": "Gifts", "slug": "gifts", "parent_id": "extras"},
                  {"id": "bears", "name": "Stuffed animals", "slug": "stuffed-animals", "parent_id": "gifts"},
                  {"id": "other-gifts", "name": "Gifts", "slug": "other-gifts"}]
        _, _, page = checkout([product("bear", category_ids=["bears"]),
                               product("balloon", category_ids=["gifts"]),
                               product("vase", category_ids=["other-gifts"]),
                               product("not-assigned", category_ids=[], collection="Website Addons")], groups)
        self.assertEqual(list(page.addons), [])

    def test_only_a_true_boolean_checkbox_selects_a_checkout_product(self):
        groups = [{"name": "Website Add-ons", "slug": "website-add-ons"},
                  {"name": "Balloons", "slug": "balloons", "parent": "Website Add-ons"}]
        products = [product("value-" + str(i), checkout_addon=value, collection="Balloons")
                    for i, value in enumerate((False, None, 0, 1, "true", "false", [], {}))]
        missing = product("missing", additional_collections="Birthday\nWebsite Add-ons")
        del missing["checkout_addon"]
        products += [missing, product("checked", checkout_addon=True)]
        _, _, page = checkout(products, groups,
                              checkout_addon_products=[row["slug"] for row in products])
        self.assertEqual(list(page.addons), ["checked"])

    def test_stale_metadata_and_product_suggestions_cannot_override_checkboxes(self):
        products = [product("flowers", addon_products=["bear", "chocolates", "missing"]),
                    product("bear", category_ids=["extras"]), product("chocolates", checkout_addon=True),
                    product("balloon"), product("standalone", checkout_addon=True)]
        _, _, page = checkout(products, [{"id": "extras", "name": "Addons", "slug": "addons"}],
                              checkout_addon_products=["balloon", "bear", "missing"])
        self.assertEqual(list(page.addons), ["chocolates", "standalone"])
        self.assertEqual(len([form for form in page.forms if "data-checkout-addon" in form["attrs"]]), 2)

    def test_unavailable_external_and_unpriced_extras_cannot_be_added(self):
        products = [product("sold-out", availability="sold-out", checkout_addon=True),
                    product("external", order_url="https://example.test/order", checkout_addon=True),
                    product("private", listed=False, checkout_addon=True),
                    product("call-for-price", price_cents=None, checkout_addon=True),
                    product("sized", price_cents=None, sizes=[{"name": "Large", "price": "12.00"}],
                            checkout_addon=True),
                    product("free", price_cents=0, checkout_addon=True)]
        _, _, page = checkout(products, checkout_addon_products=[row["slug"] for row in products])
        self.assertEqual(list(page.addons), ["sized", "free"])
        self.assertEqual(page.addons["free"]["options"][0]["data-cents"], "0")
        self.assertEqual(page.addons["sized"]["options"][0]["value"], "0")

    def test_each_rendered_size_is_accepted_by_the_checkout_catalog_validator(self):
        products = [product("chocolates", price_cents=1200, checkout_addon=True,
                            sizes=[{"name": "Small box", "price": "12.00"}, {"name": "Large box", "price": "20.00"}]),
                    product("bear", price_cents=1500, sizes=[{"name": "Large", "price": "25.00"}],
                            checkout_addon=True),
                    product("balloon", price_cents=None, sizes=[{"name": "Trio", "price": "18.00"}],
                            checkout_addon=True)]
        data, _, page = checkout(products, checkout_addon_products=[row["slug"] for row in products])
        self.assertEqual([option["value"] for option in page.addons["chocolates"]["options"]], ["0", "1"])
        self.assertEqual([option["value"] for option in page.addons["bear"]["options"]], ["-1", "0"])
        for slug, form in page.addons.items():
            for option in form["options"]:
                with self.subTest(product=slug, size=option["value"]):
                    lines = storefront_orders.catalog_lines(
                        [(slug, int(option["value"]), option["data-variant"], 2, int(option["data-cents"]))], data)
                    self.assertEqual(lines[0]["quantity"], 2)
                    self.assertEqual(lines[0]["variant"], option["data-variant"])

    def test_addon_forms_are_independent_and_summary_scroll_regions_are_labelled(self):
        _, html, page = checkout([product("bear", checkout_addon=True)])
        self.assertFalse(page.nested_forms)
        self.assertEqual(len([form for form in page.forms if "data-storefront-checkout" in form["attrs"]]), 1)
        self.assertIn("Add something extra", html)
        form = page.addons["bear"]
        self.assertIn("data-storefront-add", form["attrs"])
        self.assertEqual(form["attrs"]["aria-labelledby"], "checkout-addon-bear")
        quantity = next(field for field in form["inputs"] if field.get("name") == "quantity")
        self.assertEqual((quantity["min"], quantity["max"], quantity["value"]), ("1", "25", "1"))
        summary = next(attrs for tag, attrs in page.tags if attrs.get("class") == "checkout-summary")
        self.assertEqual(summary["aria-labelledby"], "checkout-summary-heading")
        self.assertEqual(summary["tabindex"], "0")
        lines = next(attrs for tag, attrs in page.tags if "data-cart-lines" in attrs)
        self.assertEqual((lines["role"], lines["aria-label"], lines["tabindex"]),
                         ("region", "Items in your cart", "0"))

    def test_checkout_has_no_empty_addon_section_or_guessed_products(self):
        _, html, page = checkout([product("balloons-chocolates-stuffed-animals")])
        self.assertEqual(page.addons, {})
        self.assertNotIn("data-checkout-addons", html)
        self.assertNotIn("Add something extra", html)

    def test_only_safe_published_photo_names_are_exposed_and_json_cannot_break_out(self):
        photo = "a" * 32 + ".webp"
        alt = '</script><img src="https://outside.test/pixel"> & flowers'
        products = [product("flowers", photo=photo, photo_alt=alt, checkout_addon=True),
                    product("bear", photo="b" * 32 + ".png", checkout_addon=True),
                    product("external-photo", photo="https://outside.test/photo.jpg", checkout_addon=True),
                    product("traversal", photo="../private.jpg", checkout_addon=True),
                    product("no-photo", checkout_addon=True)]
        _, html, page = checkout(products, checkout_addon_products=[row["slug"] for row in products])
        self.assertEqual(json.loads(page.photo_json), {
            "flowers": {"photo": photo, "photo_alt": alt},
            "bear": {"photo": "b" * 32 + ".png", "photo_alt": "Bear"}})
        self.assertEqual([image["src"] for image in page.images],
                         ["../assets/" + photo, "../assets/" + "b" * 32 + ".png"])
        self.assertEqual(page.images[0]["alt"], alt)
        placeholders = [attrs for tag, attrs in page.tags if attrs.get("class") == "checkout-addon-photo-placeholder"]
        self.assertEqual(len(placeholders), 5)
        self.assertEqual(sum("hidden" in attrs for attrs in placeholders), 2)
        self.assertNotIn('</script><img src="https://outside.test/pixel">', html)
        self.assertNotIn("../private.jpg", html)


if __name__ == "__main__":
    unittest.main()
