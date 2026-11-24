import unittest

from nblm import plain


class Plain(unittest.TestCase):
    def test_bold_em_heading(self):
        md = "## Summary\n**SmORFinder** finds *small* ORFs in __metagenomes__."
        self.assertEqual(plain(md), "Summary\nSmORFinder finds small ORFs in metagenomes.")

    def test_keeps_bullets_math_and_snake_case(self):
        md = "* one item\n2 * 3 = 6, file_name_here, a*b"
        self.assertEqual(plain(md), md)


if __name__ == "__main__":
    unittest.main()
