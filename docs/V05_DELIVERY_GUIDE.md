# v0.5 可复现安装、验收与交付

基准提交：`67f6fe11315812b96a676fc81032583ec70ae683`。本分支交付核心产品与安装体验；真实 Provider 接入由 Gemini 负责，不在本报告中宣称已验证。许可证未决，`publishable=false`。

## 正常使用

首先阅读 [安装与日常使用](V05_INSTALL_USAGE.md) 和 [任务生命周期](V05_TASK_LIFECYCLE.md)。日常使用既有安装和外部数据根，不需要重新生成候选包。项目导入、草稿创建、状态、历史、结果和导出由控制台与 `agenthub-admin.cmd` 提供。真实审批始终由本人在本地 Windows 控制台完成。

任务的持久状态和当前执行资格是两件事：APPROVED 是账本事实，过期、内容变化或恢复撤销纪元后可能不再可执行。普通停止、重启或验收等待结束不会延长审批，也不会通过恢复撤销它。备份恢复保留历史但撤销旧执行授权，之后需要受支持的初始化/迁移和新任务审批。

## 从源代码验证与冻结

使用 Windows CPython 3.12.10、Node 22+、仓库锁定 wheels 和已按 `NODE_MODULES_SHA256.txt` 校验的 playwright-core；不复制旧 venv，不修改全局认证配置。完整原始日志保存在每次新建的工作目录。

交付 ZIP 包含完整源码、离线 wheels 和锁定 Browser vendor，可直接作为离线复现输入。Git 功能分支不提交 `node_modules`：从纯 Git checkout 重建时，将同一交付 ZIP 中的 `tools/browser/node_modules` 放到相同相对位置，保留仓库的校验清单，再运行 Release Guard/测试运行器验证其内容。不能把缺少 vendor 或浏览器的测试标记为 PASS。浏览器可执行文件和 Python/Node 是外部前置条件，ZIP 不捆绑操作系统或浏览器。

```powershell
& <python312> -B -X utf8 scripts/run_acceptance_tests.py --work runtime/<new-test-run>
```

若开发 checkout 位于受保护用户目录，S03/K07 会拒绝其内部测试工程。使用显式 `--external-work --work <new-disposable-lab-run>`，运行器只创建全新目录，所有临时工程、数据根和测试 HOME 均隔离在其内部。不要放宽产品扫描策略。浏览器测试需要已安装浏览器或显式的本地 Playwright 缓存，不自动下载浏览器。

代码及所有回归完成后再构建一次：

```powershell
& <python312> -B -X utf8 scripts/build_version_manifest.py --channel preview --version 0.5.0-preview --build-id v05-core-20261210-r1 --baseline-id 67f6fe11315812b96a676fc81032583ec70ae683
& <python312> -B -X utf8 scripts/build_release.py --source . --stage runtime/<new-stage> --zip runtime/<existing-output>/<candidate>.zip --edition candidate --version 0.5.0-preview-candidate --channel preview --build-id v05-core-20261210-r1
& <python312> -B -X utf8 scripts/verify_candidate.py runtime/<existing-output>/<candidate>.zip
```

构建拒绝覆盖已有 stage/ZIP，清单和 sidecar 绑定文件内容。构建时间和 ZIP 时间戳参与归档，复现步骤不承诺不同时间构建的 ZIP 逐字节相同。

## 同一个冻结安装包的分阶段验收

先在独立目录执行无人值守安装、doctor、源码身份、页面、重复启动、隔离恢复副本、持久性及停止检查：

```powershell
& <python312> -B -X utf8 scripts/accept_candidate.py <candidate.zip> --work <new-ci-work> --full-tests --ci-non-interactive
```

此模式只可报告 `PARTIAL_NO_TTY`，不能变成完整业务 PASS。恢复测试使用停止后的数据副本，校验恢复撤销纪元，并核对原数据每个文件摘要没有改变。

再对**相同 ZIP**准备真实人工验收：

```powershell
& <python312> -B -X utf8 scripts/accept_candidate.py <candidate.zip> --work <new-human-work> --prepare
```

`--prepare` 安装并登记一个明确标注 SYNTHETIC/fake-workers-only 的测试工程，保存会话后停止服务，报告 `WAITING_APPROVAL`（退出码2是待人工步骤，不是PASS）。不会启动一个稍后自动回滚的倒计时。

操作者双击该工作目录中的 `approve-task.cmd`。它会进入正确安装目录、清除其它安装的环境上下文、绑定本会话数据根并打开正常审批 CLI；由本人阅读并输入确认短语。脚本不包含、不输入确认答案。审批成功后自动续跑验收，操作者无需再输入续跑命令。若审批已经完成或需要重新回读，双击 `resume-acceptance.cmd`。

`--approval-window <seconds>` 仍兼容短时观察；超时仅保存 `WAITING_APPROVAL` 和停止控制台，任务和授权纪元保留，仍可使用相同续跑入口。任务自身的有效期继续生效，运行器不延长它。

续跑重新校验 ZIP、安装源码、数据根与纪元，使用同一个任务；已成功任务只回读、校验产物及历史，不重复执行。失败、拒绝、撤销、过期或不确定任务保持 BLOCKED 并显示实际状态，不能靠续跑重置任务。真实恢复后的旧会话拒绝继续；禁止复制旧纪元或审批记录“修复”它。

每轮日志保存在 `runs/<id>/`，会话检查点保存在 `session-history/`，`acceptance.json` 只是最新投影。所有旧日志和检查点保留。OS 文件锁阻止同一会话的并发运行器，进程退出自动释放锁。

## 验收口径

单元、合成 Worker 和隔离安装自动化均不能证明真实 Gemini/Codex Worker。只有实际 TTY 审批、账本摘要、执行 attempt、RESULT_PUBLISHED、产物摘要、历史及导出都回读一致，才可把该候选的合成业务闭环记为 PASS。Provider 的生产宿主、KeyProvider、独立身份/OS隔离、资格和预算应由负责接入的工程师另行验证。未执行项目保持 NOT_RUN，外部条件缺失保持 BLOCKED。

## 已有 v0.4.2 数据的升级与备份

新安装使用新数据根；本轮不操作用户已有正式数据。需要升级已有根时，先停止所有针对该根的写入者，备份至根外，再在 v0.5 程序目录显式指定目标。以下是维护入口，路径均须替换为操作者审阅过的实际路径：

```powershell
$env:PYTHONPATH = (Resolve-Path tools/af05_migration).Path
& .venv/Scripts/python.exe -B -m ahmig inspect --data-root <data-root> --app-root <install-root> --json
& .venv/Scripts/python.exe -B -m ahmig preflight --data-root <data-root> --app-root <install-root> --json
& .venv/Scripts/python.exe -B -m ahmig apply --data-root <data-root> --app-root <install-root> --json
```

AF05 仍使用 `v0.4.2` schema / epoch402；v0.5 是产品版本，不伪造新的数据格式。只有明确的 `0.5.0-preview` 与 `0.5.0-preview-candidate` 被列入兼容范围；未知未来版本和降级被拒绝。从已完成迁移的 v0.4.2 根升级会重新绑定真实产品身份和授权纪元；审批行不改写，旧审批不能成为新执行权。

单独备份和恢复的受支持 Python API（在上述 PYTHONPATH 设置后使用）：

```python
from pathlib import Path
from ahmig import backup

# Stop every writer first; the snapshot directory must be outside data_root.
snapshot = backup.create(Path('<data-root>'), Path('<external-snapshots>'), method='mirror')
verified = backup.verify(snapshot['snapshot_dir'], expected_manifest_sha256=snapshot['manifest_sha256'])
assert verified['ok']
# A deliberate restore changes data and revokes old execution authorization.
restored = backup.restore(snapshot['snapshot_dir'], Path('<data-root>'))
assert restored['ok'] and restored['tree_matches_snapshot']
```

备份的 `snapshot_dir`、manifest SHA 和原始结果应保留。不要恢复已删除的授权纪元文件；恢复后先检查纪元状态和迁移计划，再创建新任务并由本人审批。
