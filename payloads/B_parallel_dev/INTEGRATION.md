# 集成记录

两条独立轨道已完成，单一集成者按接口契约整合：

- reporting: summarize / format_amount 可用
- exports: rows_to_csv / export_summary 可用
- src/__init__.py 统一导出七个公开函数
- 回归由 Local 执行，产物哈希写入 RESULT.json
