import unittest


def normalize(label):
    return "-".join(label.lower().split())


class NormalizationTest(unittest.TestCase):
    def test_multispace_label(self):
        self.assertEqual(normalize("Cold  START"), "cold-start")
