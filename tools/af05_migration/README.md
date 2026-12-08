# AF05 MIGRATION_PATCH — AgentHub v0.3/v0.4 -> v0.4.2

本补丁是**独立迁移引擎**，不替换产品代码，也不自带备份/账本/项目身份实现。

## 组成

- `ahmig/` — 迁移引擎（纯标准库，Python ≥3.10）
  - `api.py` 唯一对外入口 `upgrade(request)`
  - `preflight.py` 数据根/版本/纪元/租约/库完整性/空间预检
  - `detect.py` 只读探测（sqlite 三件套复制后打开，探测前后全树摘要比对）
  - `matrix.py` 20 个权威单元的兼容矩阵与不变量
  - `backup.py` 复用 AA01 镜像备份 + 逐文件 sha256 清单
  - `journal.py` 追加式日志（每行 fsync）+ 崩溃注入
  - `ae04_bridge.py` 调用 AE04 `n02.history_migrate`（不重写历史迁移）
  - `migrate.py` 增量 schema 变更（只 ADD COLUMN / CREATE INDEX/TABLE/TRIGGER）
  - `verify.py` I1–I9 + HISTORY_V2/ALLOWLIST/EPOCH 校验
  - `authorize.py` 历史审批不变成执行权（只写纪元标记，不改审批列）
- `tests/` — 合成夹具 + 21 条恢复/拒绝用例

## 安装

```
cp -r MIGRATION_PATCH/ahmig  <product>/src/ahmig      # 或独立目录
python -m ahmig.cli preflight --data-root <数据根>
```

产品树内调用（AF04 统一入口）：

```python
from ahmig import upgrade
result = upgrade({"mode": "apply", "data_root": D, "app_root": APP})
```

随包 Windows 安装的操作者说明与可直接运行的 `cmd` 示例见 [安装指南：已有数据根迁移](../../docs/INSTALL_AND_USAGE_zh.md#已有数据根迁移)。本程序树内的入口位于 `tools\af05_migration`，运行 CLI 前需把该目录加入 `PYTHONPATH`；不要照搬上面的 `cp` 示例到已安装候选。

## 非目标

- 不切换现役安装、不改 `config/data_root.json` 的指向、不动 ACTIVE_BASELINE
- 不修改冻结候选、不提交 GitHub、不调用 Codex
