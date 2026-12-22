"""Regression tests for Floranext item description parsing.

Floranext product cells frequently store custom arrangements as a generic
``Item`` placeholder line followed by the real description:

    Item
                    amaryllis

The importer must not discard the description.  The first meaningful line
becomes the item name (a leading generic placeholder is dropped) and any
remaining lines are preserved as production notes in ``recipe``.  All data
here is synthetic.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "migration-tools" / "floranext"
sys.path.insert(0, str(TOOLS))

from operational import sources  # noqa: E402

CAPTURE_HEADERS = [
    "product image",
    "product",
    "reporting category",
    "price",
    "qty",
    "subtotal",
    "tax amount",
    "discount amount",
    "row total",
]


def row(product, price="$24.00", qty="2", subtotal="$48.00", tax="$3.00",
        discount="$0.00", row_total="$51.00", category="Bouquets"):
    return ["", product, category, price, qty, subtotal, tax, discount, row_total]


class ItemRowsParsingTest(unittest.TestCase):
    def test_placeholder_cell_uses_description_as_name(self):
        items = sources._item_rows(
            [row("Item\n                    amaryllis")], CAPTURE_HEADERS
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["line_no"], 1)
        self.assertEqual(items[0]["name"], "amaryllis")
        self.assertEqual(items[0]["recipe"], "")

    def test_multiline_description_preserved_in_recipe(self):
        items = sources._item_rows(
            [row("Item\nCustom arrangement\nred roses and white lilies")],
            CAPTURE_HEADERS,
        )
        self.assertEqual(items[0]["name"], "Custom arrangement")
        self.assertEqual(items[0]["recipe"], "red roses and white lilies")

    def test_blank_lines_carry_no_content_and_are_dropped(self):
        items = sources._item_rows(
            [row("Item\nred roses\n\nwhite lilies")], CAPTURE_HEADERS
        )
        self.assertEqual(items[0]["name"], "red roses")
        self.assertEqual(items[0]["recipe"], "white lilies")

    def test_named_product_keeps_name_and_preserves_extra_lines(self):
        items = sources._item_rows(
            [row("Quiet Dawn Bouquet\nwith chocolates")], CAPTURE_HEADERS
        )
        self.assertEqual(items[0]["name"], "Quiet Dawn Bouquet")
        self.assertEqual(items[0]["recipe"], "with chocolates")

    def test_single_line_name_unchanged(self):
        items = sources._item_rows([row("Purple Passion")], CAPTURE_HEADERS)
        self.assertEqual(items[0]["name"], "Purple Passion")
        self.assertEqual(items[0]["recipe"], "")

    def test_standalone_label_survives_without_a_description(self):
        for label in ("Item", "ITEM", "item"):
            item = sources._item_rows([row(f"\r\n {label} \r\n ")], CAPTURE_HEADERS)[0]
            self.assertEqual(item["name"], label)
            self.assertEqual(item["recipe"], "")

    def test_id_and_variant_are_not_arrangement_names(self):
        items = sources._item_rows([
            row("Item\nID: F-001\nStandard"),
            row("Item\nID: F-002\nBlue iris\nGlass vase"),
        ], CAPTURE_HEADERS)
        self.assertEqual([i["name"] for i in items], ["Item", "Blue iris"])
        self.assertEqual([i["sku"] for i in items], ["F-001", "F-002"])
        self.assertEqual(items[0]["variant"], "Standard")
        self.assertIn("Glass vase", items[1]["recipe"])

    def test_separate_description_column_keeps_the_original_product(self):
        items = sources._item_rows(
            [["Item", "White roses\nNo filler"], ["Spring mix", "Use tulips"]],
            ["product", "description"],
        )
        self.assertEqual([(i["name"], i["recipe"]) for i in items],
                         [("White roses", "No filler"), ("Spring mix", "Use tulips")])

    def test_repeated_description_and_separate_options(self):
        items = sources._item_rows(
            [["Item\nBlue iris", "Blue iris"], ["Item", "Tulips\nID: F-03\nStandard"]],
            ["product", "description"],
        )
        self.assertEqual((items[0]["name"], items[0]["recipe"]), ("Blue iris", ""))
        self.assertEqual((items[1]["name"], items[1]["sku"], items[1]["variant"]),
                         ("Tulips", "F-03", "Standard"))

    def test_empty_cell_has_no_name(self):
        items = sources._item_rows([row("")], CAPTURE_HEADERS)
        self.assertIsNone(items[0]["name"])
        self.assertEqual(items[0]["recipe"], "")

    def test_placeholder_is_case_insensitive(self):
        items = sources._item_rows([row("ITEM\namaryllis")], CAPTURE_HEADERS)
        self.assertEqual(items[0]["name"], "amaryllis")

    def test_sku_extracted_from_any_line(self):
        items = sources._item_rows(
            [row("Item\nCooler arrangement\nID: KW-9921")], CAPTURE_HEADERS
        )
        self.assertEqual(items[0]["name"], "Cooler arrangement")
        self.assertEqual(items[0]["sku"], "KW-9921")

    def test_standard_variant_heuristic_unchanged(self):
        items = sources._item_rows(
            [row("Item\nStandard size bouquet")], CAPTURE_HEADERS
        )
        self.assertEqual(items[0]["variant"], "Standard")

    def test_named_product_without_standard_has_no_variant(self):
        items = sources._item_rows([row("Boutique arrangement")], CAPTURE_HEADERS)
        self.assertIsNone(items[0]["variant"])

    def test_money_category_and_ordering_preserved(self):
        rows = [
            row("Item\namaryllis", price="$24.00", qty="2", subtotal="$48.00",
                tax="$3.00", row_total="$51.00", category="Holiday"),
            row("Item\npoinsettia", price="$30.00", qty="2", subtotal="$60.00",
                tax="$3.75", row_total="$63.75", category="Holiday"),
            row("Gratuity / Tip", price="$10.00", qty="1", subtotal="$10.00",
                tax="$0.00", row_total="$10.00", category="Fees"),
        ]
        items = sources._item_rows(rows, CAPTURE_HEADERS)
        self.assertEqual([i["line_no"] for i in items], [1, 2, 3])
        self.assertEqual(
            [i["name"] for i in items],
            ["amaryllis", "poinsettia", "Gratuity / Tip"],
        )
        self.assertEqual([i["qty"] for i in items], [2.0, 2.0, 1.0])
        self.assertEqual([i["price"] for i in items], [24.0, 30.0, 10.0])
        self.assertEqual([i["subtotal"] for i in items], [48.0, 60.0, 10.0])
        self.assertEqual([i["tax"] for i in items], [3.0, 3.75, 0.0])
        self.assertEqual([i["discount"] for i in items], [0.0, 0.0, 0.0])
        self.assertEqual([i["row_total"] for i in items], [51.0, 63.75, 10.0])
        self.assertEqual(
            [i["category"] for i in items], ["Holiday", "Holiday", "Fees"]
        )

    def test_comma_amounts_parse_to_dollars(self):
        items = sources._item_rows(
            [row("Bulk order", price="$1,234.56", qty="3", subtotal="$3,703.68",
                 tax="$0.00", row_total="$3,703.68")],
            CAPTURE_HEADERS,
        )
        self.assertEqual(items[0]["price"], 1234.56)
        self.assertEqual(items[0]["row_total"], 3703.68)

    def test_missing_optional_columns_stay_none(self):
        items = sources._item_rows(
            [["Item\namaryllis", "$5.00", "1", "$5.00"]],
            ["product", "price", "qty", "row total"],
        )
        self.assertEqual(items[0]["name"], "amaryllis")
        self.assertIsNone(items[0]["tax"])
        self.assertIsNone(items[0]["discount"])
        self.assertIn(items[0]["category"], (None, ""))

    def test_recipe_is_always_a_string(self):
        for cell in ("Item\namaryllis", "Item", "", "Bouquet\nline one\nline two"):
            items = sources._item_rows([row(cell)], CAPTURE_HEADERS)
            self.assertIsInstance(items[0]["recipe"], str)


class ApplyDetailIntegrationTest(unittest.TestCase):
    """The table gate in _apply_detail must reach the fixed parser."""

    def test_apply_detail_parses_floranext_item_table(self):
        record = {}
        detail = {
            "tables": [
                {
                    "headers": ["Product Image", "Product", "Price", "Qty", "Row Total"],
                    "rows": [["", "Item\n                    poinsettia", "$30.00", "2", "$63.75"]],
                }
            ]
        }
        sources._apply_detail(record, detail)
        self.assertEqual(len(record["items"]), 1)
        self.assertEqual(record["items"][0]["name"], "poinsettia")
        self.assertEqual(record["items"][0]["row_total"], 63.75)


if __name__ == "__main__":
    unittest.main()
