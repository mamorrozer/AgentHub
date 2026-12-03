# 并行开发接口契约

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
