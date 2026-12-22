"""Verify the printed lines in the PDF used for downloads and email attachments."""
from contextlib import closing
from io import BytesIO
import sqlite3
import unittest

from pypdf import PdfReader

from app import print_documents, proposal_contracts


class ProposalLayoutTest(unittest.TestCase):
    def test_long_descriptions_leave_room_for_headers_and_numbers(self):
        proposal = {"entity_id": 1, "source": "clone", "title": "Summer celebration"}
        sections = [{"id": 1, "name": "Flowers"}, {"id": 2, "name": "Reception"}]
        items = [
            {"section_id": 1, "name": "Bouquet", "qty": 1.0, "price": 225, "row_total": 225,
             "description": "Garden roses with seasonal foliage, orchids and trailing ribbon. " * 5},
            {"section_id": 2, "name": "Centerpieces", "qty": 1250.5, "price": 12345.67,
             "row_total": 15438260.34, "description": "ExtraLongReference" * 14},
        ]
        for layout in proposal_contracts.LAYOUTS:
            with self.subTest(layout=layout), closing(sqlite3.connect(":memory:")) as db:
                html = proposal_contracts.render(proposal, {"layout": layout}, sections, items, {})
                source = print_documents.proposal_pdf_source(db, 1, html)
                pdf = PdfReader(BytesIO(print_documents.pdf_bytes(source)))
                lines = [" ".join(line.split()) for page in pdf.pages
                         for line in page.extract_text(extraction_mode="layout").splitlines()]
                headers = [line for line in lines if line.startswith("Description")]
                self.assertEqual(headers, ["Description Qty Unit price Amount"] * 2)
                self.assertIn("Bouquet 1.0 $225.00 $225.00", lines)
                self.assertIn("Centerpieces 1250.5 $12,345.67 $15,438,260.34", lines)
