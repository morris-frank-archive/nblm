import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import nblm

NOW = datetime(2026, 12, 3, 12, tzinfo=UTC)


class Limits(unittest.TestCase):
    def ledger(self, d):
        f = Path(tempfile.mkdtemp()) / "limits.json"
        f.write_text(json.dumps(d))
        return mock.patch.object(nblm, "LIMITS", f)

    def test_free_a_day_after_the_hit(self):
        self.assertEqual(nblm.free_at({"limited": "2026-12-03T10:00:00+00:00"}), datetime(2026, 12, 4, 10, tzinfo=UTC))
        self.assertIsNone(nblm.free_at({}))

    def test_lines_count_the_last_day_and_the_limit(self):
        d = {
            "a@x": {
                "started": ["2026-12-02T11:00:00+00:00", "2026-12-03T09:00:00+00:00"],
                "limited": "2026-12-03T10:00:00+00:00",
            },
            "b@x": {"started": [], "limited": "2026-12-01T10:00:00+00:00"},
        }
        with self.ledger(d):
            a, b = nblm.limits(NOW)
        self.assertIn(" 1 audio", a)
        self.assertIn("est. free", a)
        self.assertTrue(b.endswith("available"))


if __name__ == "__main__":
    unittest.main()
