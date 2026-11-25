import unittest
from unittest.mock import patch

from nblm import cite, hms, source

TOP = {
    "ABCD1234": {
        "title": "Fung-AI: An AI/ML-driven pipeline.",
        "date": "2026-03-01",
        "publicationTitle": "PLOS Computational Biology",
        "creators": [{"creatorType": "author", "lastName": n} for n in ("Berman", "Lee", "Kim")],
    }
}
LIB = (TOP, {"fungaianaimldrivenpipeline": "ABCD1234"})


class Publish(unittest.TestCase):
    def test_cite(self):
        self.assertEqual(
            cite(TOP["ABCD1234"]),
            "Berman et al. (2026). Fung-AI: An AI/ML-driven pipeline. PLOS Computational Biology.",
        )
        self.assertEqual(cite({"title": "T", "creators": [{"name": "WHO"}]}), "WHO (n.d.). T.")

    @patch("nblm.zotero_slug", return_value="team")
    def test_source_matches_zotero_filename_with_copy_suffix(self, _):
        c, url = source("Berman et al. - 2026 - Fung-AI An AIML-driven pipeline (1).pdf", "1", LIB)
        self.assertTrue(c.startswith("Berman et al. (2026)"))
        self.assertEqual(url, "https://www.zotero.org/groups/1/team/items/ABCD1234/library")

    def test_source_unmatched_is_cleaned(self):
        self.assertEqual(source("Seeing_Like_a_State.pdf", "1", LIB), ("Seeing Like a State", ""))
        self.assertEqual(source("A Book -- Author -- isbn -- md5 -- Archive", None, LIB), ("A Book", ""))
        self.assertEqual(
            source("https://arxiv.org/pdf/2211.08553v1", None, LIB)[1], "https://arxiv.org/pdf/2211.08553v1"
        )

    def test_hms(self):
        self.assertEqual((hms(391), hms(3700)), ("6:31", "1:01:40"))


if __name__ == "__main__":
    unittest.main()
