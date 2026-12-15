# R17-D07 失败与缺陷清单

目标快照：`r17/final-core` @ `dfc1551`（对照 `723eb9e`）
严重性：BLOCKER / HIGH / MEDIUM / LOW

---

## D07-F01（MEDIUM）`ah_status` 对产品自带项目策略直接崩溃

**现象**：对一个只含项目级授权、没有 `default_project` 的项目（即 `provider-setup.cmd authorize` 正常写出的形状），`ah_status` 返回：

```json
{"ok": false, "error": {"code": "ConfigError", "message": "unknown project: agenthub"}}
```

**最小复现**（真实 MCP stdio）：

1. 临时项目写入 `.agenthub_personal/worker_policy.json`：

```json
{"projects": {"<项目名>": {"enabled": true, "antigravity": {"enabled": true,
  "auth_status": "logged_in", "subscription_status": "available",
  "models": ["gemini-4-neon-high"]}}}}
```

2. `tools/call ah_status {"project": "<临时项目>"}`

**根因**：`agenthub_workers/provider_cli.py:181`

```python
worker_proj = str(policy_doc.get("default_project") or "agenthub")
codex_gate = ext_cfg.codex_gate(policy_doc, worker_proj)
```

`agenthub_ext/config.py:43-46` 在 projects 中找不到该键时抛 `ConfigError`，未降级为“本项目不适用 codex gate”。

**后果**：外部 Agent 的第一个只读调用失败；`ah_status` 是 Leader Skill 的入口工具。读操作失败不影响安全边界，但会让调用方误判为“系统不可用”。

**建议**：`codex_gate` 对未知项目返回 `eligible=false, reasons=["PROJECT_UNKNOWN"]`；或在 doctor 中用项目名优先、`default_project` 仅作回退。

**证据**：`D:\AgentHub\evidence\r17-d07-dfc1551\evidence\R02.json`

---

## D07-F02（LOW）派发失败结果回显“未采集”的产物路径

**现象**：在 `ARTIFACT_MISSING` / `TIMEOUT` / `INVALID_JSON` 三种失败中，`status` 正确（`REJECTED`/`TIMEOUT`），但 `artifacts` 字段仍回显：

```json
[{"path": "outputs/out.txt", "sha256": null, "bytes": null}]
```

**最小复现**：`tools/call ah_dispatch_task`，Worker 只写产物不回执（或直接超时），检查返回的 `artifacts`。

**根因**：`agenthub_workers/provider_cli.py` 在启动前用 `expected_artifacts` 构造 `artifacts` 列表，失败分支未清空或标注 `NOT_COLLECTED`。

**后果**：只看 `artifacts[].path` 的下游 Agent 可能把“声明产物”当成“已产出证据”；`sha256=null` 目前是唯一线索。

**建议**：失败时 `artifacts=[]`，或显式 `{"state": "NOT_COLLECTED"}` 并禁止与成功结果同构。

**证据**：`evidence/D02.json`、`evidence/D04.json`、`evidence/D05.json`

---

## D07-F03（MEDIUM）A12 套件无法在合规数据根下直接运行

**现象**：在 `dfc1551` 上直接 `python -m tests.a12.runner`：

- A12-012 报 `DataRootRefusal: DATA_ROOT_INSIDE_APP`（沙箱在 `runtime/a12-runs/.../sandbox/data`）
- 改到外部证据根后，A12-003 报 `ValueError: ... is not in the subpath of <repo>`

**根因**：`tests/a12/harness.py:20` 把证据根/沙箱固定在应用目录内；`tests/test_a12_cross_layer_acceptance.py:198` 假设沙箱一定在仓库内（`relative_to(ROOT)`）。

**后果**：产品收紧“数据根不得位于程序目录”后，随包验收套件在干净克隆或 CI 上不可直接运行，A12 覆盖率虚高（PENDING/跳过）。

**建议**（测试侧，最小改动）：
1. `EVIDENCE_ROOT` 支持 `A12_EVIDENCE_ROOT` 环境变量（已在本轮验证有效）
2. `relative_to(ROOT)` 加 `try/except ValueError`

**证据**：`a12-run.txt`（失败）、`a12-run3.txt`（补丁后 15 PASS）

---

## D07-F04（BLOCKER）冻结候选无法通过发行卫生门禁

**现象**：

```
REFUSE: release hygiene gate failed: MACHINE_PATH, VENDOR_MISSING
(R17-A10-R5.md, docs/R17_B08_DOUBAO_WORKER_READINESS.md, tools/browser/node_modules)
```

**定位**：
- `R17-A10-R5.md:50-51`：`D:/AgentHub/personal-v060-r14/install/.../site-packages`、`$env:LOCALAPPDATA/...`
- `docs/R17_B08_DOUBAO_WORKER_READINESS.md`：同类本机路径
- `tools/browser/node_modules` 未安装（vendored 依赖缺失）

**后果**：`dfc1551` 这一提交本身不能生成发行包。工作树中已有这两处文档修改但**未提交**，因此“当前磁盘状态能构建、已提交候选不能构建”。

**处置**：提交文档修正；CI 在构建前执行 `npm ci --prefix tools/browser`（或把 vendored 依赖纳入构建前置检查）。

**状态更新**：`50638ee` 已提交文档修正；在该提交上安装 vendor 依赖后构建通过（1740 文件，`93aa5c16…428c0e52`）。本项降级为“已修复，需保留 CI 前置”。

**证据**：`release/build-refusal-pristine.txt`

---

## D07-F05（BLOCKER）候选在验收期间未冻结

**现象**：验收开始时 `723eb9e`（联合候选不完整）；中段 `dfc1551`（17 个新提交）；结束时 `50638ee`（发行卫生修正），且中途存在 2 个未提交文档修改。

**后果**：任何“通过/不通过”都必须绑定具体 SHA；本轮在 detached `dfc1551` 与 `50638ee` 两份快照上分别复跑（结果一致），但仍无法签发发行结论。

**建议**：发布流程引入 `RELEASE_CANDIDATE` 冻结（tag 或 `refs/r17/rc-*`），验收期间禁止移动；验收报告只接受冻结 SHA。

**证据**：`D:\AgentHub\evidence\r17-d07-*` 两套 `RESULTS.json` 的 `commit` 字段

---

## D07-F06（LOW）安装与 Doctor 对同一状态给出不同结论，且向导只能交互运行

**现象**：
- `install.cmd` 第 5 步：`WARN`（`DATA_ROOT_UNSET`）
- 紧接着 `doctor.cmd --explain`：`结论: FAIL`（`shipped_doctor FAIL / E_INTERNAL_CHECK`）
- 设置 `AGENTHUB_DATA_DIR` 后：`结论: PASS`
- `wizard.cmd --data-root <path>` 在无 TTY 下阻塞，无法脚本化完成首次配置

**后果**：无头安装无法自动到达“Doctor PASS”，安装器与 Doctor 的严重级别口径不一致，容易误判安装失败。

**建议**：安装器把“未配置数据根”统一标为 `WARN + NEXT wizard.cmd`；`wizard.cmd` 提供 `--yes` 非交互路径（仅写数据根，不做授权）。

**证据**：`release/install-output.txt`、`release/doctor-installed.txt`

---

## D07-F07（BLOCKED，非缺陷）合成 provider 在 `dfc1551` 被资源绑定拒绝

**现象**：`ah_dispatch_task` 返回 `BLOCKED / RESOURCE_NOT_READY`，未启动 Worker。

**根因**：`agenthub_orchestration/mcp_runtime.py:59-70` 对 `permission_state=VERIFIED` 的任务要求 `resolve_binding(host_bindings(), target, test_only=False)` 成功；合成 pin（`AGENTHUB_AGY_EXE=python.exe`）与真实 registry/capability matrix 不一致，被拒绝。

**判定**：这是收紧后的 fail-closed 行为，符合安全预期；但它使“无真实 provider 授权”的环境无法通过 MCP 端点验证 Worker 端到端。`723eb9e` 上同一路径可成功，说明差异来自 B02 集成，而非派发机制回归。

**要解除 BLOCKED**：owner 明确授权一次有界真实调用（真实 `agy`/`codex`，单次、限额、可审计），或在测试宿主上显式注入受支持的路由（不能靠修改产品 registry 伪造）。

**证据**：`evidence/D01.json`（`dfc1551`）与 `D:\AgentHub\evidence\r17-d07-final-20261215\evidence\D01.json`（`723eb9e`，RESULT_READY）