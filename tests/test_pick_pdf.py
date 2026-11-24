import unittest

from nblm import pick_pdf

MB = 1_000_000


def att(key, size=None, ctype="application/pdf", mode="imported_file"):
    links = {"enclosure": {"length": size}} if size is not None else {}
    return {"key": key, "data": {"contentType": ctype, "linkMode": mode}, "links": links}


class PickPdf(unittest.TestCase):
    def test_pdf_over_snapshot(self):
        kids = [att("SNAP", 9 * MB, "text/html", "imported_url"), att("PDF", 1 * MB)]
        self.assertEqual(pick_pdf(kids)["key"], "PDF")

    def test_larger_pdf(self):
        self.assertEqual(pick_pdf([att("PAGE1", 1 * MB), att("FULL", 4 * MB)])["key"], "FULL")

    def test_huge_scan_loses_to_smaller_full(self):
        self.assertEqual(pick_pdf([att("SCAN", 120 * MB), att("FULL", 4 * MB)])["key"], "FULL")

    def test_unknown_sizes_first(self):
        self.assertEqual(pick_pdf([att("A"), att("B")])["key"], "A")

    def test_linked_file_and_none(self):
        self.assertIsNone(pick_pdf([att("LINK", 1 * MB, mode="linked_file")]))
        self.assertIsNone(pick_pdf([]))


if __name__ == "__main__":
    unittest.main()
