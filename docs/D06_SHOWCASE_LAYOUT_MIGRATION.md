# R17-D06 · 源码目录迁移与 GitHub 产品展示收口

> 分支 `r17/d06-product-layout`，基于 `558e4c8`（A09-R2 收口提交，其上已含 A07-R2 `de53f5c` 深度目录治理、A08 `d16e598` README 与 4K 架构图、A09 `083fd6f` GitHub Pages）。
> 本任务只做「把已有成果整合成可合入核心分支的迁移方案」，不改核心业务逻辑，不部署、不 push、不动其他工作树。

## 1. 结论先行

| 项目 | 迁移前（A09-R2） | 迁移后（D06） |
| --- | --- | --- |
| 展示站位置 | `website/`（仓库根，占一个顶级条目） | `docs/website/`（文档资产同级于 `docs/assets/`） |
| 仓库根跟踪条目 | 27（11 目录 + 16 文件） | **26（10 目录 + 16 文件）** |
| 站点图片兜底路径 | `../docs/assets/*` | `../assets/*`（= `docs/assets/`） |
| Pages 组装源 | `cp -R website/. _site/` | `cp -R docs/website/. _site/` |
| 发布地址 | `https://mamorrozer.github.io/AgentHub/` | 不变 |
| 产品版本 / build_id | `0.6.1-preview-candidate` / `v061-r17-a07-r2` | 不变（本任务不含产品代码变更） |
| `source_digest` | `sha256:57e595e4…` | 按新布局重算（具体值见 `VERSION.json`，`doctor` 复核一致） |

深色科技风官网、4K 架构图（3840×2160）、中英文 README、精简根目录全部保留；A07-R2 的 `src/`、`adapters/`、`docs/leader/`、`docs/AGENTHUB_CAPABILITIES.md` 位置不变。

## 2. 为什么放 `docs/website/` 而不是保留 `website/`

任务给的倾向是「优先放 `docs` 下的独立子目录」，A07-R2 的 MODULE_MAP 也写明「Pages 与架构图可直接放 `docs/`、`docs/assets/`，不新增根条目」。所以按倾向执行：

- **根目录不再为站点付费**：根目录只剩 10 个目录 + 16 个文件，第一眼就是 `README.md`、`START_HERE.md`、`install.cmd`。
- **和素材同域**：架构图、界面截图本来就在 `docs/assets/`，站点在 `docs/website/`，部署时的复制关系是「隔壁目录 → 站点 assets」，比跨根目录复制更容易读。
- **部署不依赖目录名**：Pages 走 `GitHub Actions` 源，artifact 由 workflow 组装，站点内全部相对路径，`/AgentHub/` 子路径不需要改写。

保留 `website/` 只有在一种情况下更划算：以后改用 **Settings → Pages → Deploy from branch → `/docs`** 这种传统源。那样站点根必须正好是 `docs/`，现在的 `docs/website/` 会被挂到 `/AgentHub/website/`。**当前方案明确走 Actions，不兼容那种设置**，README 里写清楚了。

## 3. 改了哪些文件

| 文件 | 改动 | 原因 |
| --- | --- | --- |
| `website/** → docs/website/**`（12 个跟踪文件整体移动，另新增 1 个校验脚本） | `git mv` | 站点整体下沉，保留文件历史 |
| `.github/workflows/pages.yml` | 3 处路径 + 2 处注释 | 组装源改成 `docs/website/`，状态检查脚本路径同步 |
| `docs/website/scripts/showcase_sync.py` | `REPO_ROOT` 改为向上找 `VERSION.json`；所有 `website/` 文本改 `docs/website/` | 站点深了一层，不能再假设「站点父目录就是仓库根」 |
| `docs/website/preview.ps1` | 同上；图片/录像改为只复制进 `.preview/` 产物，不再写回 `assets/img/` | 本地预览不该污染源码树，否则 `doctor` 会把副本当源码漂移 |
| `docs/website/index.html` | `data-fallback` 改 `../assets/*`；页脚「本站状态源」链接改 `blob/main/docs/website/status.json`；页脚站点外链补 `rel="noopener"` | 站点深一层后旧兜底路径会 404；顺带修掉 A09-R2 遗留的唯一一条 `no-rel` 链接 |
| `docs/website/assets/js/site.js` | 注释里的路径与说明 | 与实现保持一致 |
| `docs/website/README.md` | 目录树、命令、部署说明、新增「为什么放在 `docs/website/`」与状态口径段 | 文档不能指向已不存在的路径 |
| `src/agenthub_runtime/version.py` | `DIGEST_EXCLUDE_DIRS` 增加 `.preview`、`.shots` | 站点预览产物与截图不是源码；不排除就会出现「跑过一次预览 → doctor 报源码漂移」 |
| `scripts/release_guard.py` | `EXCLUDE_DIR_NAMES` 增加 `.preview`、`.shots` | 同一条边界，打包侧也要一致，否则预览产物会进包 |
| `docs/MODULE_MAP.md` | 根目录 26 条目、`docs/` 行加入 `docs/website/`、第 4 节重写 | 迁移后的目录事实与兼容机制要有一处权威说明 |
| `README.md` / `README.en.md` | 仅状态块的来源行（脚本生成） | 由 `showcase_sync.py` 自动改写，没有手改 |
| `VERSION.json` | `source_digest`、`source_file_count` | 布局变了摘要必须重算，否则 `doctor` 报「源码已漂移」 |
| `.gitignore` | 新增 `_site/` | 本地复刻 Pages 组装时不污染状态 |
| `tests/test_d06_showcase_layout.py` | 新增 5 条布局契约断言 | 站点搬回根目录、路径只改一半、状态源漂移都会直接失败 |
| `scripts/migrate_showcase_layout.py` | 新增 | 可重放的迁移脚本（见第 6 节） |
| `docs/website/scripts/verify_pages_build.py` | 新增 | 不联网、不部署地复刻 `pages.yml` 的 build 步骤（用 Python 写，避免 Windows `core.autocrlf` 把脚本转成 CRLF） |

## 4. 验证证据（全部本机实跑）

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| 状态单一来源 | `python docs/website/scripts/showcase_sync.py --check` | `[OK]`，`index.html` 19 处 `data-status` 与 `status.json` 一致 |
| 离线全量回归 | `python -m unittest discover -s tests -t . -q` | 924 tests / 12F + 38E；基线（A09-R2 同机）919 tests / 13F + 39E，**新增失败 0（逐条比对失败名，集合差为空）**，反而修好 2 项 |
| 发行卫生门禁 | `python scripts/release_guard.py --mode tree` | `ok=True`、`blocking=0`（本机有 pinned `tools/browser/node_modules`；干净检出会报既有的 `VENDOR_MISSING`，CI 用 `npm ci` 补齐，与本次迁移无关） |
| 发行卫生门禁（包模式） | `python scripts/release_guard.py` | `blocking_total=431`，与基线逐项一致（全部是 `docs/host_lifecycle_evidence/*`、`docs/archive`、`docs/security_qualification/*` 里的既有开发机路径） |
| 候选包构建 | `python scripts/build_release.py --stage … --zip … --version 0.6.1-preview-candidate --channel preview --edition candidate` | 1687 文件（文本定稿前实测，示例 SHA `ce4b230c…`）；包内 `docs/website/` 13 个文件、根目录无 `website/`、18 个根 `.cmd` 转发壳齐全、`.preview` 未进包 |
| N01 身份 | `python -m agenthub_runtime doctor --json` | `identity.source_digest` 与 `VERSION.json` 记录一致（本次重算）；唯一 FAIL 是 `DATA_ROOT_UNSET`（本机未配数据根，fail-closed 预期行为） |
| 导入引导 | `sitecustomize` + `PYTHONPATH=<root>;<root>\src` | `agenthub_runtime / l01 / agenthub_workers / personal.controller.controller / engine.agenthub / n02 / agenthub_ux / personal.panel.server / agenthub_orchestration` 全部可导入 |
| Pages 组装 | `python docs/website/scripts/verify_pages_build.py` | `_site` 11 个文件 / 2.5 MB，无站点根绝对路径，canonical = `/AgentHub/`，无工具目录泄漏 |
| 站点自检（1440×900） | `node check.js http://127.0.0.1:8099/AgentHub/ 1440 900` | 19 处状态一致、3 张图全部加载（架构图 3840px）、无横向溢出、`bad: []`、控制台 0 报错 |
| 站点自检（390×844） | 同上，宽 390 | 无横向溢出，中英切换后仍无溢出 |
| 中英文 | `?lang=en` 深链 | 标题、导航、能力矩阵、aria 全部切到英文，`<html lang>` 同步 |

截图（本轮交付目录 `r17-d06-product-layout/`，共 8 张）：桌面首屏、桌面整页、英文首屏、移动首屏、英文移动首屏、架构区、能力矩阵、验收证据区。

## 5. 状态与能力的单一来源（不虚构完成度）

- 版本 / 构建号：`VERSION.json`（`version`、`channel`、`build_id`）唯一权威。
- 能力阶段：`docs/AGENTHUB_CAPABILITIES.md` 唯一权威。
- 展示站：`docs/website/status.json` 只做下发，`showcase_sync.py --check` 只保证「三处文字一致」，**不能证明能力跑通**。
- 最终对外发布前，能力阶段必须换成总控 D01 的真实验收证据；本任务没有新增任何「已验证」标签，也没有把 Planned 写成已实现。

## 6. 最终合入步骤（给核心分支）

D01 正在核心集成，源码大量仍在旧路径，所以**不要**用本分支直接全仓库重命名。按下面顺序做：

1. 在核心分支确认仍是旧布局：`git ls-tree --name-only HEAD | findstr website`。
2. 跑一次可重放迁移（幂等，已迁过会直接返回 `ALREADY_MIGRATED`）：

   ```bat
   python scripts\migrate_showcase_layout.py --dry-run
   python scripts\migrate_showcase_layout.py --apply
   ```

   它会做 `git mv website docs/website`、改写站点/workflow 内的 `website/` 前缀、修 `data-fallback`、把两个脚本改成用 `VERSION.json` 定位仓库根、`refresh_identity.py --write` 重算摘要、最后跑一遍状态同步。
3. 手工补三处（脚本不猜）：`docs/MODULE_MAP.md` 根条目数、`docs/website/README.md` 的路径说明、`docs/website/scripts/verify_pages_build.py` 与 `scripts/migrate_showcase_layout.py` 两个新文件。
4. 冲突处理：`README.md` / `README.en.md` 的 `SHOWCASE:STATUS` 块、`docs/website/assets/data/status.js`、`docs/website/index.html` 的 `data-status` 文本都是生成物——冲突时直接跑 `python docs/website/scripts/showcase_sync.py` 重写，不要手工合并。
5. `VERSION.json` 只允许对 `source_digest` / `source_file_count` 取本分支的值；`version` / `channel` / `build_id` / `baseline_*` 以核心分支为准。
6. 验收命令（缺一不可）：

   ```bat
   python docs\website\scripts\showcase_sync.py --check
   python tests\offline\run_offline.py
   python scripts\build_release.py --stage %TEMP%\d06-stage --zip %TEMP%\d06.zip --version <核心版本> --build-id <核心 build> --channel preview --edition candidate
   python scripts\release_guard.py
   python docs\website\scripts\verify_pages_build.py
   ```
7. 只有以上全绿、且 D01 给出真实能力证据后，才谈 Pages 首次发布（`confirm_publish=publish` 手动触发）。

## 7. 发布包边界

- 站点 13 个文件（`index.html`、css/js、status.js、favicon、工具脚本）随源码包进入 `docs/website/`，不引入运行时依赖；这是**有意保留**的，源码包本身已包含 `docs/`，站点留一份可让包自解释。
- 架构图/截图/演示录像只存在 `docs/assets/`，构建期复制；`preview.ps1` 现在只往 `.preview/` 里复制，仓库里不会出现第二份图片。
- `.preview/`、`.shots/`、`_site/` 一律不入库，并且已经从源码摘要（`DIGEST_EXCLUDE_DIRS`）和发行包（`EXCLUDE_DIR_NAMES`）两侧同时排除——本地跑预览不会再让 `doctor` 报源码漂移，也不会把预览产物打进 ZIP。
- `pages.yml` 组装时显式删掉 `scripts/`、`preview.ps1`、`README.md`、`*.gitignore`，只发布站点本身；本地复刻脚本额外检查「工具目录/仓库文档不得出现在 artifact 里」。

## 8. 已知偏差与没做的事

- 本机解释器是 **3.13.16**，产品要求 `>=3.12,<3.13`；`run_offline.py` 的版本检查因此 FAIL，`doctor` 给出 WARN。属环境差异，不是本次改动引入。
- `release_guard.py` 的 431 条阻塞项全部是既有问题（`docs/host_lifecycle_evidence/*`、`docs/archive`、`docs/security_qualification/*` 里的开发机路径），与 A09-R2 基线逐项相同；未在本任务清理，避免把发行策略和布局迁移混在一起。tree 模式的 `VENDOR_MISSING` 同样是既有状态（`tools/browser/node_modules` 不提交，CI 用 `npm ci` 生成）。
- 未部署 Pages、未 push、未改 `.github/workflows/release-check.yml`、未动其他工作树。
- 未新增任何「生产就绪」表述；`status.json` 的版本与计数保持 A09-R2 的口径。
- 唯一触及产品代码的改动是摘要/打包排除集合各加两个目录名（`.preview`、`.shots`）。它不改变任何运行时行为，只堵住「本地预览 → 源码漂移 / 预览产物进包」这条路径；`tests/test_ad02_digest_exclusions` 与 `test_ad01_digest_contract` 复跑通过。
- `docs/website/.gitignore` 与其 `assets/img/.gitignore` 会随源码包进 ZIP（1 个文件几十字节，只影响包内整洁度，不影响运行）。要去掉可在 `pages.yml`/打包侧再排除，本任务没做。

## 9. 合入建议

1. **先合布局，再合展示**：`r17/d06-product-layout` 是一个自包含提交（含 `git mv`），建议整体 squash-merge 到核心分支；若核心分支仍为旧布局，用第 6 节的迁移脚本重放，而不是 cherry-pick。
2. **合并顺序**：A07-R2 → A08 → A09/A09-R2 → D06。前三个已经在本分支祖先里，D06 只解决「站点占根目录条目」这一个遗留问题。
3. **合入后必须重跑**：`showcase_sync.py --check`、`tests/offline/run_offline.py`、`build_release.py` + `accept_candidate.py`、`release_guard.py`、`verify_pages_build.py`。
4. **不要**在合入时手工合并 `README` 状态块、`status.js`、`index.html` 的 `data-status` 文本——它们是生成物，跑一次同步脚本即可。
5. Pages 首次发布仍属后续决策，需要总控批准并在真实仓库里手动 `confirm_publish=publish`；本分支只保证 artifact 可构建、可校验。