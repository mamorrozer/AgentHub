# G02 — AgentHub 性能与实际收益验收报告

- 生成时间（UTC）：`{{GENERATED_AT}}`
- 复用模块根目录：`{{EFFOPS_ROOT}}`（A01 / A03 / A04 / B01 / B04 / B05 + B02 / B03 / A05）
- **自动化验收判定（离线 Harness + 历史复算 + 仿真）**：**`{{HARNESS_VERDICT}}`**（通过闸门：`{{GATES_SUMMARY}}`）
- **在线真实 Token 节省率判定**：**`{{LIVE_TOKEN_VERDICT}}`**（本阶段 0 次真实在线模型调用；缺失 Token 保持 `UNKNOWN`，绝不将字符压缩率冒充 Token 节省率）

---

## 一、历史真实证据复算（`HISTORICAL_RECOMPUTE`）

{{HISTORICAL_TABLE}}

### 历史口径差异与不可直接对比原因

{{HISTORICAL_CAVEATS}}

---

## 二、统一基准对比摘要（10 场景 × 4 路径）

> 说明：本表严格区分本地假 Worker 实测（`LOCAL_HARNESS_MEASURED`）与 B01/B04/B05 调度仿真（`SIMULATED / PREDICTED_NOT_MEASURED`）；Prompt 字符降幅与轮询字节降幅属于协议/上下文工程指标，**不等同于 Token 节省率**。

{{COMPARISON_TABLE}}

---

## 三、分栏明细数据（实测 vs 仿真）

{{MATRIX_TABLE}}

---

## 四、自动 PASS/FAIL 判定明细

{{GATES_TABLE}}

---

## 五、诚实边界声明

1. 本次一键验收全部基于固定 fixture、历史真实工件、确定性假 Worker（0 次在线模型请求）与本机真实 `unittest` / `py_compile` / `time.perf_counter()` 测量完成。
2. 所有未上报或假 Worker 场景的 Token 均严格保持 `UNKNOWN`，Leader 主会话编排 Token 在历史工件中也保持 `UNKNOWN`。
3. 如需给出在线模型真实端到端 Token 节省结论，须在获得正式批准的最小在线对照实验后，传入真实遥测日志并启用 `--strict-live-tokens` 复核。
