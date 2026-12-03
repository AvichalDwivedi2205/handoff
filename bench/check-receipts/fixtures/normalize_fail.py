import unittest


def normalize(label):
    return label.lower().replace(" ", "-")


class NormalizationTest(unittest.TestCase):
    def test_repeated_whitespace(self):
        self.assertEqual(normalize("Cold  START"), "cold-start")
