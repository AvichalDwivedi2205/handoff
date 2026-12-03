import hashlib
import unittest


class ChecksumTest(unittest.TestCase):
    def test_empty_checksum(self):
        self.assertEqual(
            hashlib.sha256(b"").hexdigest(),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        )
