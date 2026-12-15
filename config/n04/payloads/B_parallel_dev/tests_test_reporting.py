import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.reporting import summarize, format_amount


class ReportingTest(unittest.TestCase):
    def test_summarize_total(self):
        result = summarize([{"price": 100, "qty": 2}], tax_rate=0.1, discount=50)
        self.assertEqual(result["subtotal"], 200)
        self.assertEqual(result["total"], 165.0)
        self.assertEqual(result["currency"], "CNY")

    def test_format_amount(self):
        self.assertEqual(format_amount(165, "CNY"), "CNY 165.00")

    def test_summarize_custom_currency(self):
        result = summarize([{"price": 10, "qty": 1}], currency="USD")
        self.assertEqual(result["currency"], "USD")


if __name__ == "__main__":
    unittest.main()
