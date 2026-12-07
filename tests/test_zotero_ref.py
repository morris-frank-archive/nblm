import unittest
from unittest import mock

import nblm


class ZoteroRef(unittest.TestCase):
    def test_group_link(self):
        ref = nblm.zotero_ref("https://www.zotero.org/groups/42/team/collections/ABCD1234")
        self.assertEqual(ref, ("/groups/42", "collections", "ABCD1234"))

    def test_personal_links(self):
        with mock.patch.object(nblm, "me", return_value={"userID": 7, "username": "someone"}):
            self.assertEqual(
                nblm.zotero_ref("https://www.zotero.org/someone/items/ABCD1234/library"),
                ("/users/7", "items", "ABCD1234"),
            )
            self.assertEqual(
                nblm.zotero_ref("zotero://select/library/collections/WXYZ9876"), ("/users/7", "collections", "WXYZ9876")
            )

    def test_not_zotero(self):
        self.assertIsNone(nblm.zotero_ref("papers/groups/42/items/ABCD1234"))


class Match(unittest.TestCase):
    lib = ({"ABCD1234": {}, "WXYZ9876": {}}, {"lifeanddeath": "ABCD1234", "elife46923v1pdf": "WXYZ9876"})

    def test_key_title_filename(self):
        self.assertEqual(nblm.match("ABCD1234 · Sokol 2022 · Life.pdf", self.lib), "ABCD1234")
        self.assertEqual(nblm.match("Sokol et al. - 2022 - Life and death", self.lib), "ABCD1234")
        self.assertEqual(nblm.match("elife-46923-v1.pdf.pdf", self.lib), "WXYZ9876")

    def test_unknown(self):
        self.assertIsNone(nblm.match("2026-01-15 Bayer meeting.md", self.lib))
        self.assertIsNone(nblm.match("ZZZZ9999 · gone.pdf", self.lib))


class PaperTitle(unittest.TestCase):
    lib = ({"ABCD1234": {"title": "Life and death"}, "WXYZ9876": {}}, {})

    def test_one_paper(self):
        self.assertEqual(nblm.paper_title(["ABCD1234 · Sokol 2022 · Life.pdf"], self.lib), "Life and death")

    def test_several_untitled_or_unknown(self):
        self.assertIsNone(nblm.paper_title(["ABCD1234 · a.pdf", "WXYZ9876 · b.pdf"], self.lib))
        self.assertIsNone(nblm.paper_title(["WXYZ9876 · b.pdf"], self.lib))
        self.assertIsNone(nblm.paper_title(["notes.md"], self.lib))
