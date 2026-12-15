# R17-D07 独立验收框架

面向“用户视角 + 攻击者视角”的系统级验收集：真实 MCP stdio JSON-RPC、独立子进程、临时数据根、合成 Worker。

## 目录

```
audit/r17_d07/
├── REPORT.md               # 验收报告（结论、方法与证据等级、发行阻断）
├── ACCEPTANCE_MATRIX.md    # 逐项矩阵（D07 / B07 / A12 / 发行）
├── FAILURES.md             # 缺陷：最小复现、严重性、根因
├── cases.py                # 19 个系统级用例
├── runner.py               # 运行器：RESULTS.json + SHA256SUMS
├── harness/
│   ├── env.py              # 子进程环境与一次性工作区
│   ├── mcp.py              # 真实 stdio MCP 客户端（逐行留痕）
│   └── fixtures.py         # 合成 Worker、Host Trust、trust root、provider pin、额度
└── tools/
    ├── probe_setup.py      # 开发探测：授权链是否可达
    ├── probe_mcp_dispatch.py
    └── probe_installed_mcp.py  # 安装包 Worker MCP 握手
```

## 运行

```powershell
cd <候选或验收工作树>
$env:PYTHONPATH="$PWD;$PWD\src"
python -B -X utf8 -m audit.r17_d07.runner --out D:\AgentHub\evidence\<bundle>
# 或只跑部分
python -B -X utf8 -m audit.r17_d07.runner --only P01,R02,D01 --out <dir>
```

要求：CPython 3.12.x（`cryptography` 必需）；证据目录必须在仓库之外。

## 设计约束

- 每个用例一个一次性工作区：`<repo 的上级>\_d07_runtime\<case>-<time>-<pid>`
- 子进程环境：`AGENTHUB_DATA_ROOT_MODE=test` + `AGENTHUB_TEST_DATA_ROOT=<临时根>`，绝不触碰真实数据根
- Host Trust 在临时根内用产品自身 API 供应；trust root / quota ledger 均走产品 API
- Worker 是合成桩（`fixtures.STUB_WORKER`），模拟 Antigravity 事件协议；不发起任何真实模型请求
- 证据：`evidence/<ID>.json`、`transcripts/<ID>-*.log`、`RESULTS.json`、`SHA256SUMS.txt`

## 判定口径

`PASS` 表示断言成立；`FAIL` 表示候选违反验收要求；`BLOCKED` 表示无法建立结论（未授权真实调用、人工 TTY、上游资源门禁）。

注意：`dfc1551` 上派发类用例的 `RESULTS.json` 原始状态为 `FAIL`，因为断言“必须到达 Worker”未满足；报告与矩阵按 `BLOCKED` 裁定，原因是 `RESOURCE_NOT_READY` 属于收紧后的 fail-closed（见 `FAILURES.md` D07-F07）。

## 复现 B07 / A12

```powershell
# B07 回归（在 r17-b07-audit 工作树）
$env:PYTHONPATH='D:\AgentHub\dev\r17-b07-audit'
$env:R17_B07_REPO='<candidate>'; $env:R17_B07_B03_REPO='<candidate>'; $env:R17_B07_A10_REPO='<candidate>'
python -B -m unittest audit.r17_b07.tests.test_b01_audit
python -B -m unittest audit.r17_b07.tests.test_b03_audit
python -B -m unittest audit.r17_b07.tests.test_a10_audit

# A12（在候选工作树；沙箱必须放在应用目录外）
$env:A12_EVIDENCE_ROOT='D:\AgentHub\evidence\<bundle>\a12-runs'
python -B -X utf8 -m tests.a12.runner
```

A12 需要两处测试侧补丁（`tests/a12/harness.py` 支持 `A12_EVIDENCE_ROOT`；`tests/test_a12_cross_layer_acceptance.py` 对 `relative_to` 容错），原因见 `FAILURES.md` D07-F03。