# -*- coding: utf-8 -*-
"""S03 · AgentHub multi-project onboarding and permission workbench.

This package is a *control plane*, not a new authority:

* project registration is delegated to ``personal.workbench`` (the existing
  ``agenthub.panel.projects/1`` registry);
* online execution authorization is delegated to ``personal.authorization``;
* source file read scope is delegated to K07 (``tools/local_bridge``), whose
  policy is generated here and validated by K07's own ``policy-lint`` before it
  is written;
* task/artifact/memory/history views are read from ``personal.core`` /
  ``personal.workbench`` / ``personal.v14.memory``; nothing is duplicated.

The only thing this package owns is the **grant ledger** (which requested read
or write scope is active), and a grant can only narrow what K07 or the
Controller already allow.  It never widens them.  No directory-string check in
this package is advertised as OS isolation.
"""
from __future__ import annotations

__version__ = "0.3.0-s03"

SCHEMA_CATALOG = "agenthub.s03.catalog/1"
SCHEMA_PROFILE = "agenthub.s03.project-profile/1"
SCHEMA_SCAN = "agenthub.s03.scan/1"
SCHEMA_IDENTITY = "agenthub.s03.source-identity/1"
SCHEMA_GRANT = "agenthub.s03.grant/1"
SCHEMA_GRANTS = "agenthub.s03.grants/1"
SCHEMA_GRANT_PREVIEW = "agenthub.s03.grant-preview/1"
SCHEMA_IMPORT_PLAN = "agenthub.s03.import-plan/1"
SCHEMA_API = "agenthub.s03.api/1"

MODES = ("read_only", "files_writable", "task_workspace")
MODE_LABELS = {
    "read_only": "只读",
    "files_writable": "指定文件可写（写入独占工作区）",
    "task_workspace": "任务独占工作区",
}

LIMITATIONS = [
    {
        "id": "no_os_isolation",
        "title": "不是 OS 隔离",
        "detail": ("本工作台只做应用层路径检查与授权投影；它不创建受限令牌、"
                   "AppContainer、沙箱或内核过滤驱动。获得同账号写权限的本地进程"
                   "仍可能绕过这些检查。"),
    },
    {
        "id": "reparse_point",
        "title": "Windows reparse point 仍有盲区",
        "detail": ("导入扫描与 K07 会拒绝符号链接/junction，并对普通目录做 realpath "
                   "一致性检查；但挂载点、云占位符等非 symlink reparse tag 需要 "
                   "K07 的可选 fsutil 探针，仍有未覆盖变体。"),
    },
    {
        "id": "hardlink",
        "title": "硬链接按文件身份拒绝",
        "detail": ("K07 对 nlink>1 的普通文件返回拒绝；本工作台的写租约也只允许在"
                   "独占工作区内创建新文件，不跟随硬链接。硬链接仍可能被有写权限的"
                   "进程在检查之后创建，属于残余竞态。"),
    },
    {
        "id": "toctou",
        "title": "TOCTOU 打开窗口",
        "detail": ("路径校验与实际 open 之间仍存在时间窗口。K07 在读取前后比对 "
                   "dev/ino/size/mtime 并在变化时返回 E_CHANGED，但不能证明解析过程"
                   "从未经过重定向，也不能防住原子替换。"),
    },
    {
        "id": "k07_read_only",
        "title": "K07 当前只读",
        "detail": ("K07 没有写入、删除、shell 或策略管理工具。所谓“可写”只表示"
                   "任务独占工作区内的写租约；源工程始终只读，任何原地修改都不被"
                   "本工作台授权。"),
    },
    {
        "id": "no_execution",
        "title": "导入扫描不执行项目代码",
        "detail": ("扫描只做目录遍历、文本读取和元数据哈希；不运行项目自带脚本、"
                   "构建系统、测试或 Git 命令。检测到的测试命令只作为建议，"
                   "必须由用户或既有 Controller 显式执行。"),
    },
]

__all__ = [
    "__version__", "MODES", "MODE_LABELS", "LIMITATIONS",
    "SCHEMA_CATALOG", "SCHEMA_PROFILE", "SCHEMA_SCAN", "SCHEMA_IDENTITY",
    "SCHEMA_GRANT", "SCHEMA_GRANTS", "SCHEMA_GRANT_PREVIEW",
    "SCHEMA_IMPORT_PLAN", "SCHEMA_API",
]
