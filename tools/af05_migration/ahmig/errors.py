# -*- coding: utf-8 -*-
"""Stable refusal vocabulary for AF05.

Every refusal is a *typed* stop: a code, a human message and machine detail.
Nothing in this package is allowed to fall back silently; an unknown situation
is `E_UNCLASSIFIED`, never a guess.
"""
from __future__ import annotations


class Refusal(RuntimeError):
    """A decision that must stop the caller."""

    def __init__(self, code: str, message: str, detail: dict | None = None,
                 *, stage: str = "preflight", recoverable: bool = False):
        super().__init__("%s: %s" % (code, message))
        self.code = code
        self.message = message
        self.detail = detail or {}
        self.stage = stage
        self.recoverable = recoverable

    def payload(self) -> dict:
        return {"ok": False, "code": self.code, "error": self.message,
                "stage": self.stage, "recoverable": self.recoverable,
                "detail": self.detail}


CODES = {
    # root / declaration
    "E_ROOT_MISSING": "数据根不存在",
    "E_ROOT_NOT_DIR": "数据根不是目录",
    "E_ROOT_TOO_BROAD": "数据根是盘符/文件系统根目录",
    "E_ROOT_INSIDE_APP": "数据根位于程序树内部",
    "E_ROOT_LOOKS_LIKE_INSTALL": "该目录是安装树（含 VERSION.json / agenthub_data_root.py），不是数据根",
    "E_ROOT_DECLARATION_MISMATCH": "显式数据根与环境/配置文件声明不一致",
    "E_ROOT_DECLARATION_CONFLICT": "环境变量与 config/data_root.json 指向不同目录",
    "E_ROOT_READONLY": "数据根不可写",
    "E_ROOT_EMPTY": "数据根为空，没有可迁移的数据",
    "E_ROOT_NOT_DATA_ROOT": "目录不含任何数据根标记，拒绝按数据根处理",
    # version / epoch
    "E_VERSION_UNKNOWN": "无法判定数据根版本",
    "E_VERSION_UNSUPPORTED": "来源版本不在受支持升级范围",
    "E_VERSION_TOO_NEW": "数据根版本高于本迁移工具",
    "E_EPOCH_AHEAD": "数据纪元高于目标版本",
    "E_DOWNGRADE_BLOCKED": "目标版本不消费的权威单元会成为孤儿数据",
    "E_EPOCH_MARKER_CORRUPT": "数据纪元标记损坏",
    # runtime / lease
    "E_LOCK_HELD": "迁移锁被持有",
    "E_SERVICE_RUNNING": "数据根仍被运行中的服务占用",
    "E_RUNTIME_LEASE_FOREIGN": "运行期选择器声明该数据根属于另一个版本",
    # database
    "E_DB_NOT_SQLITE": "文件不是可读的 SQLite 数据库",
    "E_DB_CORRUPT": "SQLite 完整性检查失败",
    "E_DB_LOCKED": "数据库被其他连接锁定",
    "E_UNSUPPORTED_FORMAT": "单元格式不在目标版本可迁移范围",
    # json
    "E_JSON_INVALID": "JSON 无法解析",
    "E_REGISTRY_CORRUPT": "项目登记表损坏",
    "E_DUPLICATE_NAME": "短名冲突",
    "E_IDENTITY_CONFLICT": "同一项目根存在多个身份",
    # backup
    "E_BACKUP_MISSING": "快照不存在",
    "E_BACKUP_INCOMPLETE": "快照清单缺文件",
    "E_BACKUP_TAMPERED": "快照字节与清单不符",
    "E_BACKUP_UNUSABLE": "快照无法作为 SQLite 打开或完整性检查失败",
    "E_BACKUP_HASH_MISMATCH": "快照整体摘要与调用方期望不符",
    "E_BACKUP_DIR_UNWRITABLE": "快照目录不可写",
    "E_SNAPSHOT_NOT_VERIFIED": "迁移只能建立在已验证快照之上",
    # resources
    "E_DISK_SPACE_INSUFFICIENT": "可用空间不足以完成快照与迁移",
    # AE04 / integration
    "E_AE04_MODULE_MISSING": "目标安装树缺少 AE04 的 history_migrate",
    "E_AE04_CONTRACT": "AE04 迁移模块不符合约定调用契约",
    "E_AE04_FAILED": "AE04 账本迁移报告失败",
    "E_AD06_REFRESH_FAILED": "AD06 允许表刷新失败",
    # product writer / single-writer ordering
    "E_PRODUCT_MODULE_MISSING": "目标安装树缺少 src/n02/store.py，无法委托产品写入器",
    "E_PRODUCT_CONTRACT": "产品账本写入器子进程未按约定返回结果",
    "E_PRODUCT_MIGRATION_FAILED": "产品账本写入器执行失败",
    "E_PRODUCT_MIGRATION_INCOMPLETE": "产品写入器未按 N04.1 列集完成升级",
    "E_MIXED_WRITERS": "同一账本存在两个迁移写者且顺序不确定",
    # journal / state
    "E_JOURNAL_CORRUPT": "迁移日志损坏",
    "E_JOURNAL_IN_PROGRESS": "存在未完成的迁移，必须续跑或回滚",
    "E_JOURNAL_COMPLETED": "迁移已完成；重复执行只做幂等校验",
    "E_MIGRATION_FAILED": "单元迁移失败",
    "E_VERIFY_FAILED": "迁移后不变量校验失败",
    "E_ROLLBACK_FAILED": "回滚失败",
    "E_ROLLBACK_REFUSED": "回滚前置条件不满足",
    "E_ROLLBACK_VERIFY_FAILED": "回滚后字节级校验不一致",
    "E_INJECTED_FAILURE": "测试注入的失败",
    "E_UNCLASSIFIED": "未分类错误（不猜测）",
}
