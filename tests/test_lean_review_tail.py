import unittest

from agenthub_orchestration.lean_submit import review_tail


class ReviewTail(unittest.TestCase):
    def setUp(self):
        self.patch = "--- a/src/a.cpp\r\n+++ b/src/a.cpp\r\n@@ -1 +1 @@\r\n-old\r\n+new\r\n"
        self.tail = "--- a/tests/a.cpp\n+++ b/tests/a.cpp\n@@ -0,0 +1 @@\n+int main() {}\n"
        self.report = dict(review_scope="full", patches_verified=True, production=self.patch,
                           test_review=dict(path="tests/a.cpp", snippet="int main() {}", reported_line=1))

    def test_lossless(self):
        row = review_tail(self.report, self.patch + self.tail)
        self.assertEqual(row["production"] + row["review_tail"], self.patch + self.tail)
        self.assertEqual(row["test_review"]["reported_line"], 1)
        self.assertNotIn("snippet", row["test_review"])
        self.assertIn("snippet", self.report["test_review"])

    def test_fallback_is_unmodified(self):
        for data in [None, self.patch, self.tail+self.patch, self.patch+self.tail+"x"*6000]:
            self.assertIs(review_tail(self.report, data), self.report)
        for change in [dict(review_scope="focused"), dict(patches_verified=False),
                       dict(production="see production.patch"), dict(test_review={"path":"tests/x.py"})]:
            row = {**self.report, **change}
            self.assertIs(review_tail(row, self.patch+self.tail), row)
