import unittest
from unittest import mock
from urllib.error import HTTPError

import nblm


def answers(*codes):
    """send() raising each code in turn as an HTTPError, then returning "ok"."""
    left = list(codes)

    def send():
        if left:
            raise HTTPError("https://notebooklm.google.com/x", left.pop(0), "", {}, None)
        return "ok"

    return send


@mock.patch.object(nblm, "BACKOFF", (0, 0))
class Patient(unittest.TestCase):
    def test_retries_a_429(self):
        self.assertEqual(nblm.patient(answers(429, 429)), "ok")

    def test_a_429_past_the_retries_is_throttled(self):
        with self.assertRaises(nblm.Throttled):
            nblm.patient(answers(429, 429, 429))

    def test_other_errors_are_not_retried(self):
        with self.assertRaises(HTTPError):
            nblm.patient(answers(500))


if __name__ == "__main__":
    unittest.main()
