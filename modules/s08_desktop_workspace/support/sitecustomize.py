"""S08 受控子进程的 sitecustomize：绕开本机失效的 WMI 查询。

背景：本机 ``platform.node()`` 会走 ``platform._wmi_query``，而 WMI 在当前
宿主上无响应（只读查询也会挂起）。L02 Guest 启动时 ``machine_info()`` 会
调用 ``platform.node()``，于是合成客体永远不 bind 端口——这不是 S08 的
逻辑错误，而是宿主环境故障。

这里只在 Windows 且 ``COMPUTERNAME`` 已存在时，把 ``platform.node``
替换成环境变量读取；不写入任何全局配置，只影响通过 S08 启动的子进程
（S08 把本目录放在 PYTHONPATH 最前面）。不改变 ``platform`` 的其他行为。
"""
import os
import platform

if os.name == "nt" and os.environ.get("COMPUTERNAME"):
    platform.node = lambda: os.environ["COMPUTERNAME"]  # noqa: E731
