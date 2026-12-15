# R17-D07 独立验收复跑报告（绑定冻结候选 `c2edd6d`）

- 验收框架：`audit/r17_d07`（来自 `D:\AgentHub\dev\r17-d07-acceptance`，以未跟踪文件放入冻结工作树，不进入产品提交）
- 冻结候选：`c2edd6de5f4a09859710035ccd803cec22b6710c`（本地 tag `r17-d01-rc`）
- 分支：`r17/d01-integration-rc`（detached 冻结工作树 `D:\AgentHub\dev\r17-d01-freeze`）
- 验收日期：2026-12-15
- 解释器：CPython 3.12.10（`C:\Users\Song\AppData\Local\Programs\Python\Python312\python.exe`）
- 数据根：每个用例使用 `AGENTHUB_DATA_ROOT_MODE=test` + `AGENTHUB_TEST_DATA_ROOT=<仓库外一次性目录>`（位于 `D:\AgentHub\dev\_d07_runtime\`）；真实用户数据根未触碰
- 子进程 `git status --porcelain`：空（`RESULTS.json.git_status == []`）
- 真实模型请求：0；全部合成 Worker 在 `RESOURCE_NOT_READY` 处未启动（launch counter 为空）
- 证据目录：`D:\AgentHub\evidence\r17-d01-d07-c2edd6d\`；仓库内副本：`docs/audit/r17_d01_d07/`（`RESULTS.json`、`SHA256SUMS.txt`、`evidence/`、`transcripts/`）
- 运行命令：

```
PYTHONPATH="D:/AgentHub/dev/r17-d01-freeze;D:/AgentHub/dev/r17-d01-freeze/src" \
python -B -X utf8 -m audit.r17_d07.runner --out D:/AgentHub/evidence/r17-d01-d07-c2edd6d
```

## 0. 结论

**NOT PASS（有条件）。** `RESULTS.json` 原始计数：`PASS=13, FAIL=6, BLOCKED=0, ERROR=0`。

6 个 FAIL（D01、D03、D04、X01、B01、B02）全部停在同一个原因：MCP 入口 `resolve_binding(..., test_only=False)` 对合成 provider 返回 `RESOURCE_NOT_READY`，Worker 从未启动。这是收紧后的 fail-closed 安全门禁（D07-F07），不是本轮集成引入的回归；但按验收口径“未到达 Worker 的派发用例不算 PASS”，因此 D07 仍判定 **NOT PASS**，对应候选标 **NOT READY**。

此前 D07 报告中的缺陷在本冻结 SHA 上复核结果：

| 原缺陷 | 状态 | 本轮证据 |
|---|---|---|
| F01 `ah_status` 项目级策略崩溃 | 已修复 | R02 PASS（`--data` 显示 `ok=true`，无 ConfigError） |
| F02 失败结果回显未采集产物路径 | 已修复 | D02 / D05 PASS：失败结果 `artifacts=[]`、`artifacts_state=NOT_COLLECTED` |
| F03 A12 无法在合规数据根运行 | 已修复 | `A12_EVIDENCE_ROOT=<外部>` 下 `tests.a12.runner` 18 测试 OK（13 PASS / 5 PENDING） |
| F04 发行卫生门禁 | 已修复 | 冻结树上 `release_guard --mode tree`：`ok=true, blocking_total=0`；stage `--mode package`：`ok=true, blocking_total=0` |
| F05 候选未冻结 | 已修复 | 本地 tag `r17-d01-rc` 指向 `c2edd6d`；D07、构建、ZIP 全部绑定该 SHA |
| F06 安装/Doctor 口径不一致、无头链路 | 已修复 | 干净导出树上 install 第 5 步 WARN；doctor 未配置数据根为 WARN（`DATA_ROOT_UNSET` + wizard 指引）；`wizard --yes --data-root <外部>` rc=0 后 doctor 为 PASS rc=0 |
| F07 合成 provider 被资源绑定拒绝 | **仍未解除（BLOCKED）** | D01/D03/D04/X01/B01/B02 均为 `BLOCKED / RESOURCE_NOT_READY` |

## 1. 分级矩阵摘要

- REAL_LOCAL（9 项）：P01–P04、R01–R04 全 PASS，证明真实 stdio MCP 握手/错误码、数据根 fail-closed、0-token 本地检查与路径防护、ah_status 资源发现、项目级策略、local-first 零 Worker 启动。
- SYNTHETIC（10 项）：R05、D02、D05、D06、G01 PASS；D01、D03、D04、X01、B01、B02 FAIL→全部归因 F07 绑定门禁。
- 详细逐项断言见 `ACCEPTANCE_MATRIX.md`，缺陷与处置见 `FAILURES.md`。

## 2. 结论边界

- 本轮 D07 复跑**未**签发 PASS；任何“候选已通过独立验收”的表述都不成立。
- 解除 F07 需要二者之一：（a）所有者明确授权一次有界、可审计的真实 provider 调用；（b）在测试宿主中显式注入受支持的路由（产品当前没有可不改代码启用的注入点，见 `FAILURES.md`）。本轮两者均未做，也未修改产品 registry/授权/绑定代码。
- 未 push、未部署 Pages、未修改真实用户授权与真实数据根。
