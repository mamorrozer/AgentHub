# AgentHub 许可证选择记录（历史，待所有者决定）

> 本文件原位于仓库根目录 `LICENSE_OPTIONS.md`。根目录下的“许可证选项”容易被误读为许可证授予，
> 因此 v0.4.1 发行卫生补丁把它移到 `docs/`，内容保留，仅修正与包内容不符的事实描述。

本文件只做选择说明，**不是许可证授予**。当前仓库没有 `LICENSE` 文件，默认保留所有权利；
在所有者选定并加入正式许可证文本前，不得对外宣称可自由复制、修改或再分发。

## 方案 A：MIT

适合希望朋友和外部贡献者最容易地使用、修改、再分发的场景。

- 允许商业使用、闭源衍生、再许可，只需保留版权与许可声明。
- 不提供专利授权，不要求衍生作品开源。
- 文件短、GitHub 识别度高，适合个人项目与早期社区。
- 风险：他人可以把修改版闭源发布；专利纠纷不在许可范围内解决。

## 方案 B：Apache-2.0

适合希望明确专利授权、保留较正式贡献与商标条款的场景。

- 明确专利授权；要求保留 NOTICE、标注修改、提供许可证副本。
- 衍生分发需继续遵循 Apache-2.0（不是 copyleft，但条款更多）。
- 含商标使用限制与免责声明，适合以后可能企业化或多人贡献的项目。
- 风险：文件更长，贡献者与再分发者需要遵守 NOTICE/修改标注等义务。

## 共同注意

- AgentHub 依赖 `cryptography`（Apache-2.0 OR BSD-3-Clause）、`cffi`（MIT-0）、
  `pycparser`（BSD-3-Clause）。这三个包**随 `wheels/` 分发**，由 `install.cmd` 以
  `pip install --no-index --find-links wheels` 离线安装，不访问 PyPI。
- 不捆绑 Antigravity、Codex、WorkBuddy、OpenCode、豆包等客户端或其 SDK；用户自行安装。
- 公开树不包含 ETest5/CST 比赛原始资料、个人运行证据或作者机器路径。
- 选定许可证后，需新增 `LICENSE`、更新本文件与 `THIRD_PARTY_NOTICES.md`，并在 README
  去掉 `LICENSE TBD`。
