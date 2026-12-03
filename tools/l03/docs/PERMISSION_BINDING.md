# L03 权限绑定：K07 PolicyStore 是唯一事实源

## 原则

1. **授权在 K07，不在网关。** 网关只做能力过滤和转发，不保存“这个项目可读”的本地布尔值。
2. **每次调用重新读 policy。** K07 的 `loadPolicySnapshot()` 在每次文件工具调用时重新读取 policy 文件；网关不缓存项目授权。
3. **工具可见 ≠ 可读。** `read_file` 是静态注册的工具，撤销授权后它仍然出现在 `tools/list` 里，但调用会返回 `E_PROJECT`。验收必须看调用结果，不能看工具列表或面板状态。
4. **面板/UI 状态不参与裁决。** 网关不读取控制台、前端或 Leader 的显示状态；唯一的输入是 `policy.synthetic.json` 或部署时指定的 policy 路径。
5. **失败关闭。** policy 缺失、JSON 损坏、revision 不匹配时，K07 返回错误，网关原样透传，不降级为“默认允许”。

## 默认配置

`config\policy.synthetic.json` 只注册一个项目：

```json
{
  "id": "synthetic-readonly",
  "roots": [{ "alias": "src", "path": "...\\fixtures\\project" }],
  "readOnly": true
}
```

没有真实工程，没有用户目录，没有盘符根。`PATH_SECURITY` 未通过前，这是默认且唯一的文件授权范围。

## 撤销验证

端到端演示的 `policy.revoked_*` 两项检查做了以下动作：

1. 用临时 policy 授权合成工程，`read_file` 成功。
2. 把同一 policy 改写为 `revision: demo-revoked`、`projects: []`。
3. 不重启网关，直接再次 `read_file`，得到 `E_PROJECT`。
4. 同时记录 `tools/list` 仍含 `read_file`，证明“实际拒绝”而不是“隐藏项目”。

对应证据：`evidence\demo-202612021325067\report.json` 中 `steps` 的 `policy.revoked_read_denied`、`policy.revoked_visible`。

## 路径防线

K07 在应用层执行以下检查，网关不重复实现：

| 检查 | 结果 |
| --- | --- |
| `..\` 目录穿越 | `E_PATH` / `E_ROOT` |
| 绝对路径或盘符 | `E_PATH` |
| Windows reparse point / junction | `E_REPARSE` |
| 硬链接（link count > 1） | `E_HARDLINK` |
| 根目录之外的真实路径 | `E_ROOT` |
| 项目不存在或已撤销 | `E_PROJECT` |

L03 测试 `file-policy.test.mjs` 覆盖了以下真实构造：

- `fixtures\project` 下创建指向外部目录的 junction，读取返回 `E_REPARSE`；通过 junction 列目录也被拒绝。
- 为外部文件创建硬链接，读取返回 `E_HARDLINK`。
- `..\outside.txt` 返回路径错误。
- 撤销 policy 后返回 `E_PROJECT`。

## 残余风险：TOCTOU

当前防线是 **realpath 检查 + 打开前校验**，不是操作系统级句柄锁定。真实风险窗口如下：

1. 攻击者在 `realpath` 校验通过后、`open` 之前，把已授权路径替换为 junction 或硬链接。
2. 校验与读取之间，policy 文件被替换为另一个合法 revision。
3. 读取过程中文件被原地改写，返回内容与索引哈希不一致。

K07 已在 `pathSecurity` 中声明：`applicationLevelOnly: true`、`osIsolation: false`、`toctou: "residual and documented; not an OS sandbox"`。L03 不掩盖这一点。

## 可选的加固方案（仅设计，未实施）

以下方案需要单独审批，当前 **没有修改任何系统 ACL**：

### 方案 A：受限读取进程

- 用一个低权限本地账户或 AppContainer 运行 K07。
- 只对该账户授予授权目录的 `Read` + `Execute`，不给写、不给删除。
- 网关通过 stdio 与该进程通信，进程本身不监听端口。
- 优点：把应用层检查下沉为 OS 强制。
- 代价：需要创建账户/ACL、维护进程生命周期；与当前“不修改系统 ACL”的约束冲突。

### 方案 B：隔离快照读取

- 每次授权时，把允许的文件复制/硬链接到一个只读快照目录（快照目录单独 ACL）。
- 工具只读快照，不读原目录；快照生成后原目录的 TOCTOU 不影响读取。
- 优点：读取期间原目录变化不影响结果；天然避开 junction 替换。
- 代价：快照生成有成本；硬链接快照仍可能被原文件改写，需用复制或 reflink；大工程需要增量策略。

### 方案 C：句柄优先

- 先 `open` 得到文件句柄，再对句柄做 `fstat` / `realpath` 复核，最后从该句柄读取。
- 优点：缩小 realpath 与 open 之间的窗口。
- 代价：Node 标准库对“按句柄校验 reparse/hardlink”的支持有限，需要原生扩展或 PowerShell 辅助；仍不能完全消除目录替换。

**当前决定：不实施 A/B/C。** 先以应用层策略 + 合成工程 + 撤销实测交付；PATH_SECURITY 通过后再评估 OS 级方案。

## 网关侧不做的事

- 不根据 `tools/list` 推导授权。
- 不缓存 `list_projects` 结果用于放行。
- 不在网关配置里写“允许的真实工程白名单”。
- 不把 `E_PROJECT` 降级为“空结果”。
- 不自动创建、修改或修复 K07 policy。
