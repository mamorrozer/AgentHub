import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.pricing import subtotal, total, describe


class PricingTest(unittest.TestCase):
    def test_subtotal(self):
        items = [{"price": 100, "qty": 2}, {"price": 30, "qty": 1}]
        self.assertEqual(subtotal(items), 230)

    def test_total_without_discount(self):
        items = [{"price": 100, "qty": 2}]
        self.assertEqual(total(items, tax_rate=0.1), 220.0)

    def test_total_with_discount(self):
        items = [{"price": 100, "qty": 2}]
        self.assertEqual(total(items, tax_rate=0.1, discount=50), 165.0)

    def test_discount_cannot_exceed_subtotal(self):
        items = [{"price": 10, "qty": 1}]
        with self.assertRaises(ValueError):
            total(items, tax_rate=0.1, discount=20)

    def test_describe_keeps_currency_neutral_numbers(self):
        result = describe([{"price": 50, "qty": 2}])
        self.assertEqual(result["subtotal"], 100)
        self.assertEqual(result["total"], 110.0)


if __name__ == "__main__":
    unittest.main()
