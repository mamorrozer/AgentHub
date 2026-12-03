# -*- coding: utf-8 -*-
"""Deterministic payloads for the four N04 demo workflows.

These payloads are the "work product" a fake Worker copies/commits in the lab.
They contain no credentials, no absolute machine paths and no network calls.
"""
from __future__ import annotations

from pathlib import Path

PRICING_V0 = '''"""Pricing rules for the N04 demo (v0 baseline)."""


def subtotal(items):
    """Return the untaxed, undiscounted sum of line items."""
    return sum(int(item["price"]) * int(item["qty"]) for item in items)


def total(items, tax_rate=0.1, discount=0.0):
    """Return the order total.

    v0 applies the discount *after* tax, which double-counts the tax on the
    discounted amount.  The N04 testing workflow is expected to catch this.
    """
    return round(subtotal(items) * (1 + float(tax_rate)) - float(discount), 2)


def describe(items):
    return {"subtotal": subtotal(items), "total": total(items)}
'''

PRICING_FIXED = '''"""Pricing rules for the N04 demo (fixed)."""


def subtotal(items):
    """Return the untaxed, undiscounted sum of line items."""
    return sum(int(item["price"]) * int(item["qty"]) for item in items)


def total(items, tax_rate=0.1, discount=0.0):
    """Apply the discount before tax, then round to cents."""
    base = subtotal(items) - float(discount)
    if base < 0:
        raise ValueError("discount exceeds subtotal")
    return round(base * (1 + float(tax_rate)), 2)


def describe(items):
    return {"subtotal": subtotal(items), "total": total(items)}
'''

PRICING_TESTS = '''import os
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
'''

REPORTING_SRC = '''"""Reporting helpers layered on top of pricing."""

from .pricing import subtotal, total


def summarize(items, tax_rate=0.1, discount=0.0, currency="CNY"):
    """Return a small, UI-friendly summary."""
    return {
        "subtotal": subtotal(items),
        "total": total(items, tax_rate=tax_rate, discount=discount),
        "currency": currency,
    }


def format_amount(value, currency="CNY"):
    """Format a numeric amount with a currency prefix."""
    return "%s %.2f" % (currency, float(value))
'''

REPORTING_TESTS = '''import os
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
'''

EXPORTS_SRC = '''"""CSV exports for the N04 demo."""

import csv
import io


def rows_to_csv(rows, columns):
    """Serialise a list of dict rows with an explicit column order."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def export_summary(summary):
    """Export a single summary row."""
    return rows_to_csv([summary], ["currency", "subtotal", "total"])
'''

EXPORTS_TESTS = '''import os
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
'''

PACKAGE_INIT = '''"""N04 demo package: pricing, reporting and CSV export."""

from .pricing import subtotal, total, describe
from .reporting import summarize, format_amount
from .exports import rows_to_csv, export_summary

__all__ = [
    "subtotal", "total", "describe",
    "summarize", "format_amount",
    "rows_to_csv", "export_summary",
]
'''

INTERFACE_CONTRACT = '''# 并行开发接口契约

目标：在不修改定价规则的前提下，新增 reporting 与 exports 两个独立模块。

## 文件所有权

| 模块 | 拥有文件 | 负责人 |
| --- | --- | --- |
| reporting | src/reporting.py, tests/test_reporting.py | T1 |
| exports | src/exports.py, tests/test_exports.py | T2 |
| 集成 | src/__init__.py, results/INTEGRATION.md | 单一集成者 |

## 接口

- reporting.summarize(items, tax_rate=0.1, discount=0.0, currency="CNY") -> dict
- reporting.format_amount(value, currency="CNY") -> str
- exports.rows_to_csv(rows, columns) -> str
- exports.export_summary(summary) -> str
- 禁止读写对方模块文件；只允许依赖 src.pricing 的公开函数。

## 回归

Local 在两条轨道完成后执行 `unittest discover -s tests -v`。
'''

INTEGRATION_NOTE = '''# 集成记录

两条独立轨道已完成，单一集成者按接口契约整合：

- reporting: summarize / format_amount 可用
- exports: rows_to_csv / export_summary 可用
- src/__init__.py 统一导出七个公开函数
- 回归由 Local 执行，产物哈希写入 RESULT.json
'''

REQUIREMENT_ANALYSIS = '''{
  "requirements": [
    {
      "requirement_id": "REQ-01",
      "summary": "订单合计必须先扣减折扣，再按税率计算税费，最后保留两位小数",
      "acceptance": "小计 200、折扣 50、税率 10% 时，合计应为 165.00"
    },
    {
      "requirement_id": "REQ-02",
      "summary": "折扣大于小计时必须拒绝并抛出 ValueError，不能出现负合计",
      "acceptance": "小计 10、折扣 20 时抛出 ValueError，且不返回负数"
    }
  ],
  "ambiguities": [
    {
      "requirement_id": "REQ-02",
      "question": "折扣恰好等于小计时应返回 0 还是也视为非法？"
    }
  ]
}
'''

TEST_CASES = '''{
  "cases": [
    {
      "case_id": "TC-001",
      "title": "无折扣订单按税率计算合计",
      "category": "normal",
      "requirement_ids": ["REQ-01"],
      "preconditions": "订单小计为 200，折扣为 0",
      "steps": ["调用 total(items, tax_rate=0.1, discount=0)", "读取返回值"],
      "expected": "返回 220.00"
    },
    {
      "case_id": "TC-002",
      "title": "折扣在税前扣减",
      "category": "normal",
      "requirement_ids": ["REQ-01"],
      "preconditions": "订单小计为 200，折扣为 50，税率为 10%",
      "steps": ["调用 total(items, tax_rate=0.1, discount=50)", "读取返回值"],
      "expected": "返回 165.00"
    },
    {
      "case_id": "TC-003",
      "title": "折扣等于小计",
      "category": "boundary",
      "requirement_ids": ["REQ-01", "REQ-02"],
      "preconditions": "订单小计为 100，折扣为 100",
      "steps": ["调用 total(items, discount=100)", "确认返回值"],
      "expected": "返回 0.00 或按 REQ-02 的澄清结论处理"
    },
    {
      "case_id": "TC-004",
      "title": "折扣大于小计被拒绝",
      "category": "invalid",
      "requirement_ids": ["REQ-02"],
      "preconditions": "订单小计为 10，折扣为 20",
      "steps": ["调用 total(items, discount=20)", "捕获异常类型"],
      "expected": "抛出 ValueError，且不产生负合计"
    },
    {
      "case_id": "TC-005",
      "title": "多行项目小计正确",
      "category": "normal",
      "requirement_ids": ["REQ-01"],
      "preconditions": "两行项目分别为 100x2 与 30x1",
      "steps": ["调用 subtotal(items)", "读取返回值"],
      "expected": "返回 230"
    },
    {
      "case_id": "TC-006",
      "title": "两位小数四舍五入",
      "category": "boundary",
      "requirement_ids": ["REQ-01"],
      "preconditions": "小计为 33.335，折扣为 0",
      "steps": ["调用 total(items, tax_rate=0)", "读取返回值"],
      "expected": "返回两位小数且不出现浮点尾差"
    },
    {
      "case_id": "TC-007",
      "title": "负数价格被拒绝",
      "category": "invalid",
      "requirement_ids": ["REQ-01"],
      "preconditions": "订单包含 price=-10 的条目",
      "steps": ["调用 subtotal(items)", "捕获异常或校验返回值"],
      "expected": "拒绝负数价格，不允许负小计"
    }
  ],
  "ambiguities": [
    {
      "requirement_id": "REQ-02",
      "question": "折扣恰好等于小计的边界值需要产品确认是合法零元单还是非法输入？"
    }
  ]
}
'''

SOURCE_README = '''# N04 demo source

A tiny pricing package used by the N04 workflow acceptance. No network, no
credentials, standard library only.
'''

SOURCE_REQUIREMENTS = '''# Requirements

- REQ-01: discount is applied before tax.
- REQ-02: a discount larger than the subtotal is rejected.
'''

VERSION = "0.3.0"


def payloads_for(template: str) -> dict:
    if template == "A_quick_fix":
        return {
            "src_pricing.py": PRICING_FIXED,
            "tests_test_pricing.py": PRICING_TESTS,
        }
    if template == "B_parallel_dev":
        return {
            "interface_contract.md": INTERFACE_CONTRACT,
            "src_reporting.py": REPORTING_SRC,
            "tests_test_reporting.py": REPORTING_TESTS,
            "src_exports.py": EXPORTS_SRC,
            "tests_test_exports.py": EXPORTS_TESTS,
            "src_init.py": PACKAGE_INIT,
            "INTEGRATION.md": INTEGRATION_NOTE,
        }
    if template == "C_software_testing":
        return {
            "requirement_analysis.json": REQUIREMENT_ANALYSIS,
            "test_cases.json": TEST_CASES,
        }
    if template == "R_repair_probe":
        return payloads_for("A_quick_fix")
    if template == "D_release":
        return {}
    raise KeyError("unknown template payload set: %s" % template)


def ensure_source(root) -> Path:
    """Create the frozen v0 snapshot if it does not exist yet."""
    root = Path(root)
    src = root / "src"
    tests = root / "tests"
    docs = root / "docs"
    for folder in (src, tests, docs):
        folder.mkdir(parents=True, exist_ok=True)
    files = {
        "src/__init__.py": '"""N04 demo package (v0 baseline)."""\n',
        "src/pricing.py": PRICING_V0,
        "tests/test_pricing.py": PRICING_TESTS,
        "docs/REQUIREMENTS.md": SOURCE_REQUIREMENTS,
        "README.md": SOURCE_README,
        "VERSION": VERSION + "\n",
    }
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    return root


def write_template_payloads(payload_root, template: str) -> dict:
    payload_root = Path(payload_root) / template
    payload_root.mkdir(parents=True, exist_ok=True)
    written = {}
    for name, text in payloads_for(template).items():
        target = payload_root / name
        target.write_text(text, encoding="utf-8", newline="\n")
        written[name] = str(target)
    return written
