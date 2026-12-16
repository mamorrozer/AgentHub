"""Small role-specific extracts of known local skills. No scripts or network."""

from pathlib import Path
import re


# Automatic matching is deliberately narrower than explicit skill selection.
# Each entry has allowed roles, an intent pattern, a source anchor and a
# condensed worker instruction. Only installed, matching editions are eligible.
_ALL = ("plan", "simple", "complex", "review")
_ASK = "先核对已提供的代码、文档和约束。仅当缺失决定影响交付且无法从材料查明时，一次提出一个关键问题并附建议答案。"
_RULES = {
    "grill-with-docs": (("plan",), r"领域术语|架构决策记录|\bADR\b",
                        "exploring the codebase", "沿用项目术语和已有架构决策。" + _ASK),
    "grill-me": (("plan",), r"先问|追问|澄清需求|梳理需求|需求澄清|拷问|grill me|interview me",
                 "exploring the codebase", _ASK),
    "diagnose": (_ALL, r"故障|调试|报错|异常|崩溃|修复|性能回退|\b(debug|bug|crash|regression)\b",
                 "diagnos", "从可重复的最小失败出发，逐个排查假设，确认原因后做最小修复并覆盖原反例。"),
    "tdd": (_ALL, r"单元测试|集成测试|测试驱动|补测试|回归测试|测试先行|test.first|unit tests?|red.green",
            "public interfaces", "先通过公开接口定义一个失败的行为用例，再做最小实现使其通过，然后重构。"),
    "verification-before-completion": (("review",), r".",
                                       "Evidence before claims",
                                       "依据可复现的最新验证证据判断结论，区分静态审查与实际测试，未执行的检查不得宣称通过。"),
    "codebase-design": (("plan", "complex", "review"), r"接口设计|架构设计|模块拆分|模块设计|module design",
                        "deep modules", "用精简接口封装相关行为，明确模块边界，从接口验证行为。"),
    "karpathy-guidelines": (_ALL, r"重构|精简代码|refactor", "Think Before Coding",
                            "明确假设与可检查的目标，只修改达成目标所需的代码，避免无关抽象。"),
}


def _installed(name, anchor):
    for root in (Path.home() / ".codex/skills", Path.home() / ".agents/skills"):
        for folder in (name, "superpowers-" + name):
            try:
                with (root / folder / "SKILL.md").open(encoding="utf-8-sig") as stream:
                    header = stream.read(4096)
            except (OSError, UnicodeError):
                continue
            if re.search(rf"(?m)^name: *{re.escape(name)} *$", header) and anchor in header:
                return True
    return False


def select_skills(goal: str, role: str) -> dict[str, str]:
    """Select up to two short guides. Explicit requests win within each role."""
    if not goal.strip() or re.search(r"禁用技能|不用技能|不使用技能|no skills?", goal, re.I):
        return {}
    choices = []
    for name, (roles, pattern, anchor, guide) in _RULES.items():
        if role not in roles:
            continue
        literal = rf"(?<![a-z0-9_-])\$?{re.escape(name)}(?![a-z0-9_-])"
        if re.search(rf"(?:禁用|不用|不使用|不要用|without|skip)\s*{literal}", goal, re.I):
            continue
        explicit = re.search(literal, goal, re.I)
        if explicit or re.search(pattern, goal, re.I):
            choices.append((explicit.start() if explicit else len(goal), name, anchor, guide))
    result = {}
    for pos, name, anchor, guide in sorted(choices, key=lambda item: item[0]):
        if name.startswith("grill-") and any(k.startswith("grill-") for k in result):
            continue
        if _installed(name, anchor):
            result[name] = ("指定：" if pos < len(goal) else "自动：") + guide
            if len(result) == 2:
                break
    return result
