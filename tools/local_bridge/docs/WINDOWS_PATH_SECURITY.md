# Windows 路径安全复核（V2）

结论先行：**`PATH_SECURITY` 仍然是 `BLOCKED`**。V2 把能做的应用层检查做厚了，但没有 OS 级隔离，也没有消除 Windows 路径竞态。任何“已彻底防御”的说法都不成立。

## 1. 威胁模型

被防御的对象：

- 拿到 MCP 客户端、试图用路径参数越权的调用方；
- 项目目录里已有的 junction / 符号链接 / 硬链接 / 特殊 reparse point；
- 授权配置错误或配置被放进项目目录；
- 读取过程中授权被撤销或文件被替换。

**不在防御范围**：

- 已经拥有授权目录写权限、并能持续制造竞态的本地恶意进程；
- 拥有本机管理员/SYSTEM 权限的攻击者；
- Windows 内核、文件系统驱动、云同步客户端自身的漏洞；
- 通过内存抓取、调试器、键盘记录等方式窃取本进程数据。
- 非符号链接类 reparse point 的全部变体（依赖 `fsutil` 探针，仍有盲区）。

## 2. 分层检查

### 2.1 词法与包含关系

- 拒绝 UNC（`\\server\share`）、设备路径（`\\.\`、`\\?\`）、扩展长度路径。
- 拒绝 ADS（`file.txt:stream`）、控制字符、`..`、段尾点/空格、`CON/PRN/AUX/NUL/COM1-9/LPT1-9` 等保留设备名。
- 请求路径先规范化为反斜杠，拒绝绝对路径逃逸；绝对路径必须落在某个授权根内。
- 包含判断用大小写不敏感的前缀 + 分隔符边界，避免 `C:\root2` 被误认为 `C:\root` 的子目录。

### 2.2 授权根校验

加载配置时对每个根：

1. 必须是绝对本地盘路径，不能是盘符根、`C:\Users`、`USERPROFILE`、系统/Program Files/ProgramData 树。
2. 必须已存在且是普通目录；`lstat().isSymbolicLink()` 为真直接拒绝。
3. `realpath(root)` 必须与输入路径大小写不敏感地一致；只要 realpath 发生变化，就说明中途经过了 reparse point，拒绝。
4. 根的相对路径不能命中敏感名称规则。
5. 同一工程的根不能互相嵌套或重叠。

### 2.3 逐组件检查

对请求路径的每个组件执行 `lstat`：

- `isSymbolicLink()` 为真：拒绝（Windows 的 junction 在 Node 中通常表现为 symbolic link）。
- 可选 `AH_LB_REPARSE_PROBE=fsutil`：调用 `fsutil reparsepoint query`，识别非 symlink 的 reparse tag。
- 中间组件必须是目录；最后组件只能是普通文件或目录。
- 文件 `nlink > 1`：拒绝硬链接（避免同一 inode 通过另一个名字绕过路径策略）。
- 最后再做一次 `lstat`，与第一次 `lstat` 比对 dev/ino/size/mtime/birthtime/mode，发现替换即 `E_CHANGED`。

### 2.4 realpath 复核

- `realpath(abs)` 必须仍在根的真实路径内。
- realpath 后的相对路径必须与词法相对路径一致；不一致说明经过了 8.3 短名、目录别名或其他 reparse 重定向，拒绝（`E_REPARSE_ALIAS`）。
- 解析后的真实相对路径再次过敏感规则。

### 2.5 稳定读取

- 打开文件后先 `fstat`，与路径校验时的 `lstat` 比对 dev/ino/size/mtime/birthtime/mode。
- 读取时按字节上限分配缓冲区，超限即 `E_TOO_LARGE`。
- 读完再 `fstat`，与打开时比对；再 `lstat` 路径，与句柄比对。
- 任何一步不一致：`E_CHANGED`，不返回内容。
- 哈希使用同样的稳定读取流程。

### 2.6 目录遍历

- 起始目录和每个子目录都检查 `isDirectory()` 与 `isSymbolicLink()`。
- 子项 `lstat` 拒绝 symlink/junction、可选 reparse 探针、硬链接、非普通文件/目录。
- 子目录 realpath 必须与词法相对路径一致。
- 遍历结束再次比对起始目录 inode，发现替换即失败。
- 深度、条目数、时间、文件数都有上限。

### 2.7 策略竞态

- 每次调用读取配置（以及启用时的 AgentHub 注册表），计算 revision。
- 调用结束前 `assertCurrent(revision)`；中途授权变化则丢弃结果，返回 `E_REVOKED`。
- 索引绑定 revision；授权变化后索引失效（`E_INDEX_STALE`）。

## 3. 为什么仍不是 OS 隔离

Node 的便携文件 API 没有 “handle-relative open”（相对已打开目录句柄解析子路径）能力。`open(path)` 在打开瞬间仍由 Windows 路径解析器重新解析，理论上存在 TOCTOU 窗口：

1. 校验时路径指向授权根内的普通文件；
2. 攻击者在 `open` 前把路径替换成 junction 或另一个文件；
3. `open` 可能打开非预期目标。

V2 的缓解是“打开前后比对文件身份”，能把大多数替换变成 `E_CHANGED`，但**不能证明**解析过程从未经过重定向，也不能防住拥有写权限的对手在极窄窗口内做原子替换。真实 OS 级保证需要受限令牌/AppContainer/Windows Sandbox、以句柄为根的 API，或内核过滤驱动；这些都不在本轮范围内。

## 4. Reparse Point 细节

| 类型 | Node `lstat` 表现 | V2 处理 |
|---|---|---|
| 目录 junction | 通常是 `isSymbolicLink() === true` | 拒绝 |
| 文件/目录符号链接 | `isSymbolicLink() === true` | 拒绝 |
| 硬链接 | 普通文件，`nlink > 1` | 拒绝 |
| Mount point / 卷挂载 | 可能表现为普通目录 | 依赖 realpath 变化或 fsutil 探针；**不保证全部识别** |
| 云占位符 / 其他 tag | 可能是普通文件 | 默认不识别；fsutil 探针可增加覆盖，但仍有盲区 |

`AH_LB_REPARSE_PROBE=fsutil` 是**可选加固**，不是原子保证；默认关闭是为了避免每次路径检查都启动外部进程。

## 5. 已验证的负向用例

测试使用临时目录与合成文件，不触碰真实项目。覆盖：

- `..`、绝对路径越界、前缀兄弟目录；
- UNC、设备路径、ADS、尾点/尾空格、保留设备名；
- 根目录不存在、根是文件、根是 junction/符号链接；
- 根内 junction 指向根外（本机实际创建成功，`lstat.isSymbolicLink()===true`）；
- 文件符号链接 / 硬链接（受权限影响可能 skip，但用例本身通过）；
- 文件在读取前后被替换（`E_CHANGED`）；
- 目录在遍历中被替换；
- 配置在读取中途被撤销（`E_REVOKED`）；
- 配置/审计/索引落进授权根（`E_POLICY_STATE`）；
- 敏感文件名与高置信度密钥内容（`E_SENSITIVE`）；
- 二进制与超限文件（`E_BINARY` / `E_TOO_LARGE`）。

`tests/reparse-race.test.mjs` 和 `tests/security.test.mjs` 是主要证据；`evidence/RAW_TEST_LOG.txt` 保存原始输出。

## 6. 残余风险与建议

| 残余风险 | 影响 | 建议 |
|---|---|---|
| TOCTOU 打开窗口 | 有写权限的本地进程可能替换目标 | 受限账号、只读 ACL、Windows Sandbox、专用读取账户 |
| 非 symlink reparse | 可能读到重定向目标 | 开启 `AH_LB_REPARSE_PROBE=fsutil`；对高价值目录做挂载审计 |
| 敏感内容漏检 | 高置信度模式之外的秘密可能被读 | 不授权含秘密的目录；增加项目级 `denyNames`/`denyPatterns`；外部 DLP |
| 审计不含原文 | 无法从审计还原被读内容 | 这是有意的最小化；需要内容级取证时另设受控通道 |
| HTTP Bearer | 本机进程可重放 | 随机 32+ 字符 token、仅 loopback、不要写入共享配置 |
| 索引元数据 | fast 模式可能漏掉保留 mtime 的修改 | 定期 `list_changes deep:true` 或重新索引 |

## 7. 结论

- **PATH_SECURITY = BLOCKED**：应用层检查充分，但不构成 OS 级安全边界。
- 任何对外说明必须同时给出“已检查”和“不能防御什么”。
- 在未引入受限执行环境或原生句柄 API 之前，不应把本桥用于高敏感目录的强制隔离场景。
