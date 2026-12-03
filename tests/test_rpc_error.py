import unittest

import nblm

UI = "type.googleapis.com/google.internal.labs.tailwind.orchestration.v1.UserDisplayableError"


class RpcError(unittest.TestCase):
    def test_daily_audio_limit(self):
        e = nblm.rpc_error("R7cb6c", [8, None, [[UI, [[None, [[2]]]]]]])
        self.assertIsInstance(e, nblm.AudioLimit)
        self.assertEqual(str(e), "R7cb6c: daily Audio Overview limit")

    def test_other_displayable_code(self):
        e = nblm.rpc_error("R7cb6c", [8, None, [[UI, [[None, [[7]]]]]]])
        self.assertNotIsInstance(e, nblm.AudioLimit)
        self.assertEqual(str(e), "R7cb6c: UserDisplayableError 7")

    def test_reason(self):
        e = nblm.rpc_error("s0tc2d", [3, None, [["type.googleapis.com/google.rpc.ErrorInfo", ["PERMISSION_DENIED"]]]])
        self.assertEqual(str(e), "s0tc2d: PERMISSION_DENIED")


if __name__ == "__main__":
    unittest.main()
