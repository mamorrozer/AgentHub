# R22 收尾对照

仅一题。试验副本以 5088799 的 lean_compare.py 为起点，冻结契约和隐藏检查，未应用回产品。两侧隐藏 10 项均通过。交叉复测 DIRECT 14/14，委派 13/14。DIRECT 新增的 test_bad_json 检查 NaN，Worker 使用默认 json.loads 未拒绝该输入。

独立 DIRECT 会话 48.147 秒，未缓存输入加输出 4418。委派会话 161.069 秒，已观测 1852，task_complete 携带额度错误，终审和应用未完成。额外主会话排查未分摊，完整成本和节省率未知。手选 SINGLE，非自动路由。首轮无文件，预算内返工产出候选，最终独立交付 0/1。两次 CLI 排空分别 7.766 和 140.438 秒，首助手 7.750 和 4.250 秒。第二次首次至末次工具事件 128.485 秒，不代表工具执行时间。服务端耗时、Worker Token、订阅扣减未知。最大间隔计时和类型冲突拦截在该次试验后完成，仅离线验证。

R21 旧记录 run-npn9n8vr 的 check-baseline-1.txt 命中 bytes/str 冲突。原始调用提示识别 turn_delta 第 43 行 rb 和 windows 第 42 行 rb 及 UTC 换算风险。AST 仅提供线索，不能证明变量类型。日志拦截可能保守拒绝合法类型转换修复。真实试验原件位于本地 D 盘 dev/r22 和原任务目录，数值记录见 [raw.json](raw.json)。

专项复验在仓库根设置 PYTHONPATH=src，运行 `.venv\Scripts\python.exe -B -m unittest tests.test_lean_fix_proof tests.test_lean_cli tests.test_lean_meter tests.test_lean_return`。交叉复测使用同一 src 和 test_public.py，分别将双方 test_new.py 另存为 test_direct.py 和 test_delegated.py，执行 unittest discover -s tests。隐藏检查不随包分发。
