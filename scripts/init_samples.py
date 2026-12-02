#!/usr/bin/env python
"""Create clean state for the two synthetic sample projects (first run only).

No real run history is shipped: state, events and plan drafts are created
locally from the synthetic inputs. Existing state is never overwritten.

Data root follows ``personal.runtime`` (AGENTHUB_DATA_DIR > runtime.conf.json >
install root). When the data root is outside the frozen install tree the seed
sources are copied there first, so the release tree itself stays untouched.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("AGENTHUB_PLANNER_BRIDGE", "off")
SEEDS = ("imp__ext_sample", "V14词频统计")
_SEED_SKIP = {"__pycache__", ".agenthub_personal"}


def _data_root(app_root: Path) -> Path:
    try:
        from personal import runtime

        return Path(runtime.data_root()).resolve()
    except Exception:  # noqa: BLE001 - a broken runtime module must not block samples
        return app_root


def _copy_seed(src: Path, dst: Path) -> bool:
    if not src.is_dir() or dst.exists():
        return False
    copied = 0
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        if any(part in _SEED_SKIP for part in rel.parts):
            continue
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            copied += 1
    return copied > 0


def ensure(app_root=None, data_root=None) -> list[str]:
    app = Path(app_root or ROOT).resolve()
    data = Path(data_root).resolve() if data_root else _data_root(app)

    from personal import core
    from personal.v14 import conversation

    created = []
    projects = data / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    for name in SEEDS:
        seed = app / "projects" / name
        project = projects / name
        if data != app and not project.exists():
            _copy_seed(seed, project)
        goal_file = project / "inputs" / "goal.md"
        if not goal_file.is_file():
            if project.exists() and any(project.iterdir()):
                # Never overlay an existing user directory when its packaged
                # synthetic seed is absent or incomplete.
                continue
            goal = ("合成示例项目：用 Python 标准库统计输入文本中的词频。"
                    if name == "V14词频统计" else
                    "合成示例项目：编写并测试一个小型字符串工具。")
            core.project_init(project, goal)
            (project / "src" / "sample.py").write_text(
                "def normalize(text):\n    return ' '.join(text.split())\n", encoding="utf-8")
            (project / "tests" / "test_sample.py").write_text(
                "import unittest\nfrom src.sample import normalize\n\n"
                "class SampleTests(unittest.TestCase):\n"
                "    def test_normalize(self):\n"
                "        self.assertEqual(normalize('a  b'), 'a b')\n", encoding="utf-8")
            (project / "README.md").write_text(
                "# 合成示例项目\n\n首次启动自动生成。任务尚未执行，未预置通过结果或运行历史。\n",
                encoding="utf-8")
            core.configure_steps(project, [
                {"step_id": "STEP-01", "title": "写入示例需求", "role": "requirements",
                 "agent": "local", "expected_artifacts": ["inputs/requirements.json"],
                 "depends_on": []},
                {"step_id": "STEP-04", "title": "运行示例 unittest", "role": "verify",
                 "agent": "local", "expected_artifacts": ["results/test_results.json",
                 "results/test_stdout.log", "results/test_stderr.log"], "depends_on": ["STEP-01"]},
            ], goal=goal)
            created.append(name)
            continue
        goal = goal_file.read_text(encoding="utf-8").strip()
        state = project / ".agenthub_personal" / "state.json"
        if not state.is_file():
            core.project_init(project, goal)
            created.append(name)
        draft = project / ".agenthub_personal" / "plan" / "draft.json"
        if not draft.is_file():
            try:
                conversation.chat(project=project, text=goal, mode="balanced")
            except Exception:  # noqa: BLE001 - state.json is the source of truth
                pass
    return created


if __name__ == "__main__":
    print("samples initialized:", ", ".join(ensure()) or "already present")
    sys.exit(0)
