import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import nblm


class KeepUnsynced(unittest.TestCase):
    def test_keeps_rows_of_accounts_that_did_not_sync(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(nblm, "OUT", Path(d)):
            old = [
                {"id": "a", "backend": "web", "accounts": ["x@o"]},
                {"id": "b", "backend": "web", "accounts": ["y@o"]},
                {"id": "c", "backend": "enterprise", "accounts": ["y@o"]},  # y's enterprise did not sync
            ]
            (Path(d) / "index.json").write_text(json.dumps({"notebooks": old}))
            index = {}
            nblm.keep_unsynced(index, {("web", "y@o")})  # y synced and no longer lists b: b was deleted
            self.assertEqual(list(index), ["a", "c"])


if __name__ == "__main__":
    unittest.main()
