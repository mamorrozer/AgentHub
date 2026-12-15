import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src.exports import rows_to_csv, export_summary


class ExportsTest(unittest.TestCase):
    def test_rows_to_csv_header_and_values(self):
        text = rows_to_csv([{"a": 1, "b": 2}], ["a", "b"])
        self.assertIn("a,b", text)
        self.assertIn("1,2", text)

    def test_export_summary_columns(self):
        text = export_summary({"currency": "CNY", "subtotal": 200, "total": 165.0})
        self.assertIn("currency,subtotal,total", text)
        self.assertIn("CNY,200,165.0", text)


if __name__ == "__main__":
    unittest.main()
