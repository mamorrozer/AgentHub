"""Computer Use 工具契约（MCP tools/list 与 SDK 共用同一份定义）。

契约版本：agenthub.cu.tools/1
- 输入坐标一律是**目标窗口客户区**坐标（不是屏幕绝对坐标）。
- target 可写字符串标题，也可写 {"title","hwnd","exe"} 对象。
- 所有工具都支持可选 timeout_ms；默认 8000，上限 120000。
- 工具名与任务书 12 个接口严格一致。
"""
from __future__ import annotations

import copy

TOOL_SCHEMA = "agenthub.cu.tools/1"
SERVER_NAME = "agenthub-computer-use"
SERVER_VERSION = "0.1.0-k05"

TARGET_SCHEMA = {
    "oneOf": [
        {"type": "string", "description": "窗口标题片段（唯一匹配）"},
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "title": {"type": "string", "description": "窗口标题片段"},
                "hwnd": {"type": "integer", "description": "窗口句柄（优先于 title）"},
                "exe": {"type": "string", "description": "期望的可执行文件名，如 fixture_app"},
            },
        },
    ],
    "description": "目标窗口。省略时使用当前会话绑定目标。",
}

_COMMON = {
    "target": TARGET_SCHEMA,
    "timeout_ms": {"type": "integer", "minimum": 100, "maximum": 120000, "default": 8000},
}

TOOLS: dict[str, dict] = {
    "screenshot": {
        "title": "窗口截图",
        "description": "只截取目标窗口本身（PrintWindow/GDI，不抓整屏、不需要焦点），返回截图编号与文件路径。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "save_path": {"type": "string", "description": "可选输出路径；默认写入会话 screenshots/"},
                "max_width": {"type": "integer", "minimum": 64, "maximum": 4096, "default": 1600},
                "format": {"type": "string", "enum": ["png", "bmp"], "default": "png"},
            },
            "required": [],
        },
    },
    "list_windows": {
        "title": "枚举窗口",
        "description": "枚举当前桌面可见顶层窗口（只返回标题/类名/句柄/进程，不读取窗口内容）。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "filter": {"type": "string", "description": "标题子串过滤"},
                "only_allowed": {"type": "boolean", "default": False,
                                 "description": "只返回通过应用白名单的窗口"},
                "timeout_ms": _COMMON["timeout_ms"],
            },
            "required": [],
        },
    },
    "get_window": {
        "title": "查询窗口",
        "description": "解析目标窗口的身份（hwnd、pid、类名、可执行文件、矩形、是否前台），并给出白名单判定。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {**_COMMON},
            "required": [],
        },
    },
    "launch_allowed_app": {
        "title": "启动白名单应用",
        "description": "仅启动策略中声明的 app_id（固定可执行文件 + 固定参数 + 固定工作空间），不接受任意命令行。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "app_id": {"type": "string", "description": "策略中声明的应用标识，如 fixture_probe"},
                "arguments": {"type": "array", "items": {"type": "string"}, "default": [],
                              "description": "仅允许策略内声明为 {token} 的占位参数"},
                "timeout_ms": _COMMON["timeout_ms"],
            },
            "required": ["app_id"],
        },
    },
    "click": {
        "title": "单击",
        "description": "在目标窗口客户区坐标单击。默认用窗口消息投递，不抢占主机前台焦点。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "x": {"type": "integer", "minimum": 0},
                "y": {"type": "integer", "minimum": 0},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "default": "left"},
            },
            "required": ["x", "y"],
        },
    },
    "double_click": {
        "title": "双击",
        "description": "在目标窗口客户区坐标双击（同一位置连续两次点击，含双击消息）。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "x": {"type": "integer", "minimum": 0},
                "y": {"type": "integer", "minimum": 0},
            },
            "required": ["x", "y"],
        },
    },
    "type_text": {
        "title": "输入文本",
        "description": "向目标窗口的编辑控件/焦点控件输入文本（WM_CHAR，不抢焦点）。密码框默认拒绝。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "text": {"type": "string", "maxLength": 4000},
                "replace": {"type": "boolean", "default": False,
                            "description": "先全选并删除再输入"},
                "submit": {"type": "boolean", "default": False,
                           "description": "输入完成后发送 Enter"},
            },
            "required": ["text"],
        },
    },
    "press_key": {
        "title": "按键",
        "description": "发送按键/组合键，如 ENTER、TAB、CTRL+A、SHIFT+TAB、F5。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "key": {"type": "string", "description": "键名或组合键"},
                "times": {"type": "integer", "minimum": 1, "maximum": 50, "default": 1},
            },
            "required": ["key"],
        },
    },
    "scroll": {
        "title": "滚动",
        "description": "在目标窗口指定客户区坐标发送滚轮事件（不移动系统光标）。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "x": {"type": "integer", "minimum": 0},
                "y": {"type": "integer", "minimum": 0},
                "delta": {"type": "integer", "description": "正数向上，负数向下；一格为 120"},
                "horizontal": {"type": "boolean", "default": False},
            },
            "required": ["x", "y", "delta"],
        },
    },
    "wait_for": {
        "title": "等待条件",
        "description": "轮询等待：窗口出现/消失、标题匹配、UI 元素出现、文本出现或会话状态文件变化。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "condition": {
                    "type": "string",
                    "enum": ["window_exists", "window_gone", "title_contains",
                             "ui_element", "text_visible", "state_key"],
                },
                "target": TARGET_SCHEMA,
                "value": {"type": "string", "description": "匹配值（标题/文本/UIA 名称/状态键）"},
                "timeout_ms": {"type": "integer", "minimum": 100, "maximum": 120000, "default": 5000},
                "interval_ms": {"type": "integer", "minimum": 50, "maximum": 5000, "default": 250},
            },
            "required": ["condition"],
        },
    },
    "read_ui_tree": {
        "title": "读取 UI 树",
        "description": "用 Windows UI Automation 读取目标窗口控件树（控件类型/名称/自动化 ID/边界/可用状态）；密码框只报告存在，不读值。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                **_COMMON,
                "max_depth": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
                "max_nodes": {"type": "integer", "minimum": 10, "maximum": 1000, "default": 200},
                "include_values": {"type": "boolean", "default": True},
            },
            "required": [],
        },
    },
    "stop_execution": {
        "title": "紧急停止",
        "description": "置位紧急停止标志并中断当前会话；后续所有动作在清除前一律拒绝。",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "reason": {"type": "string", "default": "manual_stop"},
                "scope": {"type": "string", "enum": ["session", "task"], "default": "session"},
                "timeout_ms": _COMMON["timeout_ms"],
            },
            "required": [],
        },
    },
}

TOOL_NAMES = tuple(TOOLS.keys())


def tools_list() -> list[dict]:
    """MCP tools/list 载荷。"""
    return [
        {"name": name, "title": spec["title"], "description": spec["description"],
         "inputSchema": copy.deepcopy(spec["inputSchema"])}
        for name, spec in TOOLS.items()
    ]


def tool_spec(name: str) -> dict:
    if name not in TOOLS:
        raise KeyError("unknown tool: %s" % name)
    return copy.deepcopy(TOOLS[name])
