# AgentHub 本地工程任务

主模型决定目标、接口、授权范围和验收。Worker 在副本中实现、自测和有限返工。控制器保留原始证据，主模型终审后明确应用。副本没有 OS 隔离。受管任务仍走原 MCP，先 dry_run。

## 先定位

在目标 Git 项目根写 brief.json。如果文件未知，先只写 `{"goal":"修复负数处理"}`。

    AH.cmd submit brief.json --focus parse

此模式只在本地读取 Git 跟踪的 src、include、tests 下常见源码，按函数名定位，按符号、文件名和模块名推荐最多五个测试。重名时可在简报内增加 `"path":"src/mod.py"`。单文件最多 500,000 字节，总量 32 MB。skipped 提示部分文件未读取。C/C++ 只做启发式定位。LOCAL_ONLY 无快照、无派单。draft 仅供检查，不能假设测试覆盖契约或依赖完整。

## 派单

核准可发送的文件后，使用完整简报。新测试路径必须不存在。

    {"goal":"修复负数处理，保留旧接口","sources":["src/mod.py"],"regression":"tests/test_mod.py","test":"tests/test_negative.py"}

    AH.cmd submit brief.json --focus parse --prove-fix
    AH.cmd submit brief.json --expect <snapshot> --prove-fix --strategy "保留类型和异常契约" --wait

已知范围且无需预览时可直接使用第二条，省略 --expect 及其值。已预览时保留快照和原参数，输入变化则重新检查。DIRECT 由主模型完成。不要将旧预览命令用作隐式授权。Python 和 C++ 普通 submit 单文件上限仍为 24,000 字节。

Python unittest 与 C++17 SINGLE 修复可使用 --prove-fix。新增功能按契约检查。C11 主机测试不代表上板。独立审查、可信本地检查、CTest 注册和高级任务见[详细参考](lean-submit-reference.md)。

## 何时缩小输入

Python SINGLE 只需改一个函数时，在完整简报中加入 `"symbol":"parse","lookup":["normalize"]`。这里的 symbol 限制写入范围，--focus 只影响预览。限一份不超过 500,000 字节的源文件，目标为唯一、无装饰器的顶层函数，片段至多 24,000 字节。Worker 可见目标片段和公开回归，控制器拼回全文并测试。lookup 可省略，最多列 12 个允许查询的同文件函数。只有剩余预算允许时才开放一次查询，消耗一次返工机会。无剩余轮次时在策略里直接给出必要接口约束。

C11 的 independent 任务可按需加入 `"advisor":"cn-deepseek"`。该角色只读目标和策略，提供一次约束建议。会占用一次调用，四次总预算下不足以再做两轮完整实施和复核。优先保留复核，有返工风险时省略 advisor。

## 终审及恢复

核对生产差异、失效断言及新增测试。新 Python 修复证明给出 matched_failures，要求旧版失败的测试和参数化子测试在候选上唯一匹配且实际成功。同一用例内部的条件分支仍需检查。review_scope 为 focused 时回执保留全部生产差异和关键断言。full、缺失证据或疑点需展开 review.patch。短 C++ 修复若回执带 review_tail，production 与 review_tail 顺序拼接即完整 review.patch，须审完两段，无需再次读盘。缺字段、超长或顺序不符则按原流程查阅全文。以上提示均不授权合入。

    AH.cmd apply <run>
    AH.cmd apply <run> --reviewed <review_id> -- <可信项目测试命令>
    AH.cmd --resume <run>

首次 apply 不带 reviewed 只预览。复测要求实际执行且通过。失败回滚后再试会归档先前记录。中断沿用原编号，未知结果不重发。统计里的 weighted_shadow 仅用于观察同组总量收益。没有摘要的接管保留已知成本，单列于 interrupted。实际订阅扣费未知。

### 复测环境和接管

新 Python 任务绑定本机解释器、版本、prefix 和 base_prefix。控制器在启动前及合入复测前核对。用 python 或 python.exe 直接启动复测时沿用绑定解释器，显式不同的 Python 路径在写入前拒绝。项目包装脚本自行调用的解释器及依赖版本仍需另行验证。历史任务保持原行为。

仅供终端人工审查时，可在 submit --wait 和 apply 的进程环境设置 AGENTHUB_LEAN_VIEW=lead。默认 JSON 不变。apply 仅在 APPLIED 且复测有通过项、无失败错误及跳过时显示单行，完整证据保留在运行目录 apply-*.json。complete_review 表示后接完整已核验补丁，required_read 列出必须打开的路径。失败时 takeover 仅列已核对检查点哈希的候选路径。保留同一会话核对候选、修正并从头验收，不给失败候选签发通过标识。中断或未知扣费状态不重复提交。
