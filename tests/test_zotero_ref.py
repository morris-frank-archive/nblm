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
