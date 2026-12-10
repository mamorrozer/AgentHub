# 原生 Windows SCM 服务入口与部署边界

已实现 `agenthub_host.service` 的原生 own-process SCM 入口，包括
`StartServiceCtrlDispatcherW`、`RegisterServiceCtrlHandlerExW`、
`SetServiceStatus` 和停止/关机事件清理。它不提供网络、命名管道、stdin
或自定义 SCM 启动命令。当前生产认证调度和隔离执行仍未完成，实际服务部署、
登录、启动、崩溃恢复和生产执行均为 **NOT_RUN**。

本次没有安装/启动服务，没有创建账户或修改 ACL、注册表、防火墙、认证设置。
Python SCM 回调测试为 **SYNTHETIC**；普通控制台连接 SCM 返回错误 1063
是 **REAL 只读原语验证**，不等于服务成功运行。

## 启动与停止语义

`run` 首先连接 SCM；成功进入 ServiceMain 后才读取配置、打开已存在的
HOST CNG 密钥和日志。控制台调用返回 `SCM_DISPATCHER_REQUIRED` / 1063，
不会回退到控制台宿主，也不会打开配置或创建密钥。

ServiceMain 报告 START_PENDING，然后执行以下检查：

1. 读取有大小上限且拒绝重复字段的公开部署与 authority 信任目录 JSON；
   原始字节 SHA-256 必须匹配服务命令行上的管理员固定值。
2. 固定服务名称、部署 Host SID 与实际 PRIMARY 进程令牌 SID 必须一致。
3. 仅打开指定名称的 HOST 密钥，固定公钥指纹必须一致；不存在时失败，
   不创建、不枚举、不复制其他用户的密钥。
4. 使用已存在且审计有效的 replay journal。恢复只把前一服务实例遗留的
   CONSUMED/RUNNING 项改为 UNKNOWN，保留消费记录和事件链，不退款或自动重试。
5. 调用生产 doctor，并保留 `SERVICE_AUTHENTICATED_DISPATCH_NOT_IMPLEMENTED`。

当前运行时始终 BLOCKED，因此报告 STOPPED、Win32 1066 和非零服务专用码，
不会报告 RUNNING。SCM 可据该错误记录服务启动失败。完整 doctor 诊断由显式
`doctor` 命令输出；服务进程也会在 dispatcher 返回后输出 JSON，但不保证 SCM
捕获 stdout。SCM 中的 generic 1066 不能替代 doctor 证据。

停止/关机控制回调只报告 STOP_PENDING 并设置事件，耗时清理在服务主线程完成。
清理关闭本实例打开的 CNG 句柄；SQLite 连接每次操作后关闭。它不删除日志、
公钥记录或证据，不终止任意 PID，也不声称已清理历史执行进程。生产运行时没有
启动工作进程，因而没有可声称已验证回收的生产 Job。清理失败仍报告服务失败。

## 公开输入和保护责任

部署 JSON 使用 `Deployment` 的固定字段：`host_instance`、`host_sid`、
`executor_sid`、`service_name`、`profile_name`。Authority JSON 是公开信任记录
数组，记录模式见 `keys.py`；不接受私钥、自动信任或从请求中提取信任根。
Host 指纹来自另行登记并固定的公钥身份。两份 SHA-256 针对文件原始字节，
修改空格或换行后也必须通过管理员流程更新固定值。

这些 pin 只有在 SCM 服务配置、Python 环境、程序目录和日志目录已经由管理员
保护时才有意义。代码不修改或证明这些 ACL，不将摘要校验冒充 OS 写隔离。
Host 和 Executor 的独立 SID、Host 密钥所属用户、SCM Log On、执行隔离与网络
策略都需要独立部署和回读验证。不得以当前交互用户的密钥替代服务身份密钥。

`doctor` 采用 immutable SQLite 只读视图，不写 WAL/SHM 或执行恢复。存在非空
WAL 时拒绝读取，要求管理员提供已静止、正常关闭且完整 checkpoint 的公开
审计副本；不要删除 WAL 来使其通过。不要对运行中的 journal 使用此离线 doctor。
当前服务的线上审计由内部正常 SQLite 锁定连接完成。离线 doctor 的通过结果
也不是生产 READY，当前其最终状态仍为 BLOCKED。

## 手工部署命令：仅供管理员审阅，本次未执行

需要独立、受保护的 Python 3.12 环境，其 site-packages 已包含审阅后的
`agenthub_host` 和依赖模块。`-I -m` 不从当前工作目录导入源码；仅在源码目录
执行命令不会满足此条件。不要删除 `-I` 来依赖当前目录或用户 PYTHONPATH。
Python 自身可以调用 SCM dispatcher，不要求额外 Python service wrapper；
是否需要企业包装器由运维决定，并应单独固定其签名与哈希。

若沿用完整 AgentHub 源树，可由管理员在专用解释器的 site-packages 放置只含一行
`<protected-install-root>` 的 `agenthub_production_host.pth`，以便 `-I` 解析受保护
安装目录。该目录必须包含 `agenthub_host` 和其固定相对路径下的
`client_integration/vendor/task27_src/launch_broker/backends/winapi.py`。
此文件及源码目录的写权限必须先经人工审核；不要使用可写临时目录、用户
site-packages、任意 PYTHONPATH，或含可执行 import 语句的 .pth。本次未创建该文件。

以下所有占位值必须来自管理员完成的部署登记，命令不得直接照填运行。服务
账户须已具备正确 Log On As Service 和凭据；账户口令通过受控管理界面配置，
不写入公开配置、文档或 shell 历史。CNG Host 密钥必须事先在该账户上下文
通过明确授权的 provisioning 建立，journal 必须是该部署已建立的持久状态。

```powershell
$imagePath = '"<dedicated-python>\python.exe" -I -m agenthub_host.service run --service-name AgentHubProductionHost --deployment "<protected-config>\deployment.json" --deployment-sha256 <deployment-sha256> --host-key-name <host-key-name> --host-key-fingerprint <host-public-fingerprint> --authority-trust "<protected-config>\authority-trust.json" --authority-trust-sha256 <authority-trust-sha256> --journal "<protected-state>\host.sqlite"'
sc.exe create AgentHubProductionHost type= own start= demand binPath= $imagePath obj= "<preprovisioned-host-service-account>"
sc.exe qc AgentHubProductionHost
sc.exe qfailure AgentHubProductionHost
# 完成管理员账户、路径、ACL、pins、密钥和 journal 审核后，方可单独批准：
sc.exe start AgentHubProductionHost
sc.exe queryex AgentHubProductionHost
sc.exe stop AgentHubProductionHost
```

当前软件的 start 预期以 1066 失败；这是尚缺认证调度与隔离能力的真实边界，
不是建议反复重启。不要配置会循环重启 BLOCKED 服务的恢复策略。已有恢复策略
必须由管理员回读，SCM crash/restart 与 Job 句柄退出回收仍须部署后的真实测试。

离线只读检查使用相同参数，将 `run` 改为 `doctor`。权限不足、服务身份不符、
文件缺失、密钥缺失或活动 WAL 都返回 BLOCKED，退出码 2；不会修复系统配置。

## 本地验证

```powershell
& "<python312>" -B -m unittest tests.test_production_service -v
```

原始证据位于 `runtime/production-host/service-red.log`、
`service-wal-red.log` 和 `service-green.log`。前两者分别保留缺失入口和
只读 WAL 防护的 RED；GREEN 记录最终测试。SCM 回调状态、清理、pin 校验和
恢复连接属于合成测试。真正服务安装、专用账户下启动、SCM stop/shutdown、
崩溃恢复和执行器回收均为 NOT_RUN。

参考 Microsoft 文档：
[SCM dispatcher 与控制台 1063](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/nf-winsvc-startservicectrldispatcherw)、
[注册控制回调](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/nf-winsvc-registerservicectrlhandlerexw)、
[报告服务状态](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/nf-winsvc-setservicestatus)、
[状态转换](https://learn.microsoft.com/en-us/windows/win32/services/service-status-transitions)。
