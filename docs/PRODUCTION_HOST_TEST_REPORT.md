# Production Host 实现与验收报告

> **后续软件收口（分支 `feat/v05-production-host-closure-20261210`）**：
> 已在 `agenthub_host` 补齐认证调度协议与 Windows Named Pipe 传输（`dispatch.py`）、文件/网络隔离 canary 资格框架（`canaries.py`）、allowlist 输出管道与带 `canary_proof` 的两阶段恢复（`windows.py`）、以及完整 `READY` 证明/两阶段生命周期与签名 `launch-fact` / `outcome-fact`（`broker.py` / `protocol.py` / `service.py`），并新增 `tests/test_production_dispatch.py` 与 `tests/test_production_canaries_and_lifecycle.py` 验证。**OS 级独立账户、AppContainer profile、SCM 服务部署与真实隔离 canary 仍为 `NOT_RUN` / `BLOCKED`**，默认 `ProductionHostBroker()` 与 `python -B -m agenthub_host doctor` 仍 fail-closed 返回 `BLOCKED`。

结论：**源代码基础设施已新增；生产执行仍为 BLOCKED，不满足全部七项验收标准。**
本轮不是 R1 安装包升级，没有启动真实 Provider Worker，也没有把尚未部署或
尚未实现的隔离链路写成 PASS。

基线：`acdcb0f509cfce6b50aec0bc6283d245e3a46917`。
独立分支：`codex/agenthub-v05-production-host`。
Python：3.12.10；Windows：11 / 10.0.26100。
机器可提供相关 Windows API，但预期 `AgentHubProductionHost` 服务查询返回
1060，当前进程为非提升、非 AppContainer 的交互身份。没有合格的独立 Executor
Token 或已登记 profile。这是部署缺失，不能解释为 OS 不支持 AppContainer。

## 实际新增

* `agenthub_host/keys.py`：Windows CNG 持久化、签名专用、不可导出 P-256；
  显式创建与打开；Authority/Host 用途及签名域分离；公钥指纹、有效期、轮换与撤销。
  打开丢失密钥失败，不自动补建；无私钥文件/任务字段/日志输出接口。
* `protocol.py`：独立生产 envelope 与 Grant 协议，完整请求摘要、生命周期时间、
  Host instance/SID、Executor SID、策略摘要与用途校验，拒绝 TEST_ONLY。
* `state.py`：事务消费 Grant/nonce，跨线程、跨进程防重放；审计哈希链与状态表
  一致性检查；进程崩溃后保持 UNKNOWN，不清除消费记录或自动重跑。
* `windows.py`：实际进程 Token/创建时间/SCM 读取；受控独立 Token 的原生
  AppContainer 挂起准备、零 capability、不可继承 Job、原子 Job 关联和子 Token
  测量。resume 校验真实签名与已持久化许可后，仍拒绝未完成的隔离 canary。
  poll/cancel/close 使用句柄；关闭失败报告且保留失败句柄供重试。
* `service.py`：原生 SCM 入口、状态/停止/关机回调、受固定摘要保护的公开配置、
  指定 Host CNG key 与现存日志启动检查。生产 doctor 受阻时报告 STOPPED/1066。
  控制台不会冒充服务，也没有无认证 stdin/HTTP/命名管道执行接口。
* `broker.py`、CLI：保留七个生命周期方法，生产支持标志为 false；兼容方法形状
  不代表基线 preview port 允许真实启动。现有安全门禁和 Provider Adapter 未改。

## 验证范围

专项最终结果：**60 run / 60 pass / 0 fail / 0 error / 0 skip**，exit 0。
原始输出为 `targeted-delivery.log`。它包含 REAL 原语与 SYNTHETIC 场景，
不是 60 次真实生产执行。

| 测试 | 证据等级与实际范围 |
|---|---|
| CNG 签名/公钥验证、私钥导出拒绝、重开、丢失、用途、轮换、撤销 | REAL API，随机可丢弃测试密钥；不是独立生产身份注册 |
| 非法签名、过期/未来 Grant、Host instance/SID、Executor SID 不匹配 | 真实 CNG 签署合成 Grant；拒绝在未部署环境中启动 |
| Grant/nonce 重放、8 路并发、状态/哈希链篡改 | SYNTHETIC 独立 SQLite；并发仅一个消费者成功 |
| 消费后的进程崩溃 | REAL Python `os._exit(19)`；重开日志 UNKNOWN 且重放被拒，非真实 SCM crash |
| SID、创建时间、SCM 配置、AppContainer 属性列表 | REAL Windows 只读 API；预期身份不取自配置声明 |
| Job 关闭后合成父子进程退出 | REAL 生命周期原语；不是完整逃逸或文件/网络沙箱测试 |
| 挂起控制、CNG resume-permit、日志持久性、取消 | REAL 同用户合成进程控制；有效签名仍因 canary 未资格验证而拒绝 resume |
| 句柄关闭失败后只重试失败句柄 | SYNTHETIC 故障注入，原生成功清理另有实测 |
| SCM 控制台拒绝 1063 | REAL 原生 dispatcher；不是服务安装/启动成功 |
| SCM 状态、停止/关机、启动/清理失败 | SYNTHETIC 回调和配置测试，非真实 SCM 重启 |
| 文件越权、网络越权、WMI/服务代理逃逸、实际独立账户 AppContainer | NOT_RUN；相关生产 admission 保持拒绝 |

完整离线回归最终 **15/15 suites PASS，exit 0**；其中全量 Python 为
**601 run / 596 pass / 5 existing skips / 0 failure / 0 error**。
最终安装夹具源快照中的 1187 个代码/UI/测试文件与交付树逐一比较，实现一致；
提交前仅移除两个新增测试文件的多余 EOF 空行，AST 不变，相关 23 项重新通过。
命令、退出码与源快照摘要见 `PRODUCTION_HOST_RESULTS.json`。
基线关键子集 38/38 PASS。首次完整回归暴露包名遮蔽导致的 16 个新错误，
已保留失败日志并增加回归测试；该次浏览器失败来自隔离 HOME 缺少已有缓存，
最终复测显式使用已有 Playwright 缓存，未下载浏览器或修改系统设置。
后续独立安装复测还暴露两个测试夹具问题：临时目录依赖预先存在的 runtime
路径，以及安装环境的 Python 启动器/控制台辅助进程影响精确进程计数。
诊断在 base interpreter 下确认额外进程为隐藏 conhost.exe；最终原语夹具使用
受控 TEMP、base interpreter、DETACHED_PROCESS 和原子子 PID 就绪标记，仍严格
核验两个进程及实际句柄退出。该夹具不证明隐藏控制台或服务代理逃逸受控。
保留原失败输出与诊断；不改生产门禁或生产创建标志。

## 独立审查与修复

1. 账本 get 跨 SQLite 快照产生并发误报：先复现失败，再用同一读事务修复。
2. 超大整数 timeout 引起 OverflowError：保留反例，先做范围判断再检查 finite。
3. 原生 close 忽略失败并提前关闭重试入口：故障注入复现，聚合报告并保留失败句柄。
4. 原生模块受同名 `client_integration` 包遮蔽：完整套件复现，固定应用内文件路径
   加载独立模块，不改 sys.path 或原包。
5. doctor 测试原先的空临时目录断言不足以证明无副作用：删除该断言，另外明确
   核验没有调用 key provisioning 与数据库打开接口，不扩大该断言的证据范围。

## 七项生产标准

| 标准 | 当前判定 |
|---|---|
| 真正的生产密钥 | OS 保护原语 REAL_PASS；独立 Authority/Host 生产注册 NOT_RUN |
| 独立、可测量执行身份 | 测量实现/原语 PASS；实际专用身份部署 BLOCKED |
| 可验证文件系统隔离 | BLOCKED：无实际独立 Token/profile 与 canary 资格验证 |
| 可验证网络隔离 | BLOCKED：无实际网络负向/正向对照及 broker/egress 资格验证 |
| 真实签名 Host Launch Fact | NOT_RUN：签名原语/许可拒绝测试不能替代实际受限启动 Fact |
| 完整进程生命周期 | 部分原语 PASS；生产 resume、输出、超时、服务恢复闭环未集成 |
| 可恢复、可审计原始证据 | 本轮日志/摘要/源代码可恢复；生产日志 ACL、外部锚及反回滚部署未验收 |

缺失项同时包含**软件未完成项**与**部署未提供项**：认证 Host 调度传输、
同一 Token/profile 下的文件和网络 canary 资格流程、实际 resume/Launch Fact/
outcome 集成仍须工程工作；账户、权限、服务、profile、Token 来源须人工部署。
仅手动填入 SID 或安装服务，不会使当前代码变成 READY。

最小人工部署与替代 VM 架构见 `PRODUCTION_HOST_DEPLOYMENT.md`；SCM 命令与
独立解释器要求见 `PRODUCTION_HOST_SERVICE.md`。未经新实测，不得删除门禁放行。

## 操作与证据边界

没有创建账户、安装/启动服务或修改既有 ACL、注册表、防火墙、认证配置。
Provider Adapter、broker_port.py、main 和 R1 ZIP 未修改。R1 SHA-256 保持
`1d941630027804d674866fd1bdc3b3eef71ac81489733aa5b8575e03e85afd39`。

保留一项测试清理事件：一次新建测试 key 名称未遵循专用删除保护格式，原始
清理失败及后续精确 key 打开失败确认均保留。恢复时曾在内存枚举 key 名元数据，
仅删除本次唯一临时 key；未导出私钥、未修改无关 key。后续只用准确已知名称，
不再枚举。见 `windows-owned-key-cleanup.json` 与 `windows-resume-red.log`。

所有测试数据均为独立合成夹具；没有执行供应商请求、迁移真实任务或重建候选包。
许可证仍未决，publishable=false。本分支交付不构成生产上线或正式发布批准。
