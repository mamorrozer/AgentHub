# G06 依赖与 venv 统一策略

## 一句话结论

**`.venv` 是唯一运行时权威；`.deps` 只是历史内嵌副本，不能和 venv 同时生效。锁文件只认精确 pin，安装时从本机解释器重建 venv，绝不复制开发机 venv。**

## 1. 为什么会有两套依赖

F02 的历史证据显示，旧 V1.4 安装同时存在：

- `.venv\Lib\site-packages`：cffi / cryptography / pycparser；
- `client_integration\.deps`：同一组包的旧副本。

旧 venv 的 `pyvenv.cfg` 还指向 `...workbuddy\binaries\python\versions\3.13.12`，而运行时是 3.13.14，出现 `BASE_EXECUTABLE_MISMATCH` / `HOME_VERSION_MISMATCH`。这不是“多装了一个包”，而是**来源不可信 + 双份版本漂移**。

## 2. 判定规则

`venv_build.dependency_strategy()` 按以下顺序判定：

| 状态 | 条件 | 级别 | 处理 |
|---|---|---|---|
| `VENV_AUTHORITATIVE` | 只有 venv 包，或 venv + `.deps` 版本一致 | PASS / WARN | 运行时只用 venv；`.deps` 可移除 |
| `W_DUPLICATE_VENDORED_DEPS` | venv 与 `.deps` 同包同版本 | WARN | 可运行，但发布包建议删除 `.deps` |
| `BLOCKED_SPLIT_BRAIN` | venv 与 `.deps` 同包不同版本 | FAIL | 阻断；移走 `.deps`，以 venv 为准 |
| `LEGACY_DEPS_FALLBACK` | 只有 `.deps`，没有 venv 包 | WARN | 不推荐；重跑安装建 venv |
| `E_LOCK_VERSION_MISMATCH` | lock 的 pin 与运行时版本不同 | FAIL | 对齐 lock 或重装指定版本 |
| `W_LOCK_PACKAGE_MISSING` | lock 里的包在 venv 与 `.deps` 都没有 | WARN | 离线可跑；需要引擎签名时 `--with-deps` |

`.deps` 不进 `sys.path` 优先位置；doctor 的 `dependencies` 检查会直接暴露 split-brain。

## 3. venv 生命周期

1. 选择本机解释器：显式 `--python` → `AGENTHUB_PYTHON` → `py -3.12` → PATH `python`。
2. 默认拒绝 WorkBuddy、Agent 沙箱、开发机工作区；只有模拟验收才用 `--allow-bundled-python`。
3. 旧 `.venv` 改名为 `.venv.previous-<random>`，不直接删除。
4. `python -m venv .venv` 新建；不复制任何现有 venv。
5. 清洗 `pyvenv.cfg` 的 `home/executable/command` 中 WorkBuddy/开发机路径，`home` 重写到本机 base prefix。
6. 写 `.venv\.agenthub-venv.json`：

```json
{
  "schema": "agenthub.venv-provenance/1",
  "base_executable": "C:\\Program Files\\Python313\\python.exe",
  "base_version": "3.13.x",
  "base_family": "OFFICIAL",
  "base_source": "explicit",
  "simulated": false
}
```

7. `verify_venv()`：marker 缺失、family 是 WorkBuddy/开发机且未标记 simulated、`pyvenv.cfg` 仍有可疑路径 → FAIL。

## 4. 可重现依赖锁

当前锁文件：`requirements.lock`（来自候选包，pin 为）：

```text
cryptography==50.0.2
cffi==2.1.1
pycparser==3.12
```

规则：

- 所有第三方包必须 `==` 精确版本，不允许 `>=`、`~=`、浮动 tag。
- 锁的目标 Python 写在 `# Target Python:` 注释；`parse_lock()` 会读取它，并计算锁文件自身 SHA-256，写入 doctor/依赖报告。
- 安装时以锁为准；离线无法安装时，只允许把缺失包标为 WARN，不能偷偷换版本。
- 不在锁里写私有 index URL、token、开发机路径。
- 需要完全可重现时，应在发布流程中用 `pip download --no-deps` 取 wheel 并补 `--hash=sha256:...`；当前锁是“精确 pin + 锁文件哈希”级别，尚未包含每个 wheel 的哈希。

生成/校验命令：

```bat
python -m agenthub_install.cli deps --root . --json
```

需要依赖时：

```bat
install.cmd --with-deps
```

不需要引擎签名时保持默认离线，不安装第三方包也能跑本地演示。

### 用户侧安装入口

| 组件 | 安装方式 | 是否随包 |
| --- | --- | --- |
| CPython 3.12 | `winget install --id Python.Python.3.12 -e`，或 python.org 安装器并勾选 Add Python to PATH | 否；`install.cmd` 只检测 |
| Node.js 22 LTS | `winget install OpenJS.NodeJS.LTS` | 否；仅 Browser / LocalBridge MCP 需要 |
| Playwright 客户端 | 随包 `playwright-core` 1.64.0，不执行 `npm install` | 是 |
| Chromium | `install-browser.cmd` 调用随包 CLI 安装 `chromium-1248` | 否；装到当前用户 Playwright 缓存 |

## 5. 浏览器依赖

| 组件 | 版本 / 安装 | 说明 |
| --- | --- | --- |
| Node.js | 22 LTS，`winget install OpenJS.NodeJS.LTS` | Browser / LocalBridge MCP 运行时 |
| playwright-core | 1.64.0，随包在 `tools/browser/node_modules` | 不执行 `npm install`，不修改全局 npm |
| Chromium | `install-browser.cmd` | 调用随包 `playwright-core/cli.js install chromium` |

`install-browser.cmd` 只下载/校验 Chromium 运行时（目标 `chromium-1248`），不发起模型请求。离线机器需要预先准备 Chromium 或设置可用的 Playwright 下载镜像；没有 Chromium 时八页和 Local 仍可用，Browser 会明确返回启动错误。

## 6. 发布包策略

- 发布包**不携带** `.venv`。
- 发布包**不携带** `client_integration\.deps`；确需兼容旧安装时，只作为归档，不参与导入。
- 发布包**不携带** `panel/state` 私人注册表、`projects` 真实用户数据、任何凭据文件。
- 发布前跑 `scripts/release_guard.py`；出现 `SHIPPED_PERSONAL_STATE` 或 `SHIPPED_VENDORED_DEPS` 即阻断。

## 7. 已知边界

- 候选包当前没有 `.deps`，所以 split-brain 由单元测试与 F02 历史证据覆盖，不是本轮候选实包复现。
- 本机没有官方 python.org，验收 venv 的 base family 是 `AGENT_RUNTIME_BUNDLED`，报告中标记 `simulated=true`。
- 未验证真实 pip 网络、私有源、企业代理；这些属于真实干净 VM 的补充项。
