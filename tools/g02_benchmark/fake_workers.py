"""Deterministic fake workers & real artifact emitters for offline benchmarking.

Zero real model calls. Fake workers write real Python files/tests and emit real
``agenthub.antigravity.run-result/2`` + ``events.jsonl`` artifacts with
``usage=None`` so A01 cost_ledger keeps missing tokens strictly as UNKNOWN.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _iso(offset_seconds: float) -> str:
    base = datetime(2026, 12, 2, 1, 0, 0, tzinfo=timezone.utc)
    return (base + timedelta(seconds=offset_seconds)).isoformat()


def emit_run_artifacts(
    workspace: Path,
    *,
    run_id: str,
    attempt_id: str,
    client_id: str,
    step_id: str,
    status: str,
    exec_seconds: float,
    queue_seconds: float = 0.05,
    role: str = "worker",
    model_id: str | None = None,
    error_code: str = "OK",
    poll_count: int = 1,
    usage: dict[str, int] | None = None,
    start_offset: float = 0.0,
) -> Path:
    """Emit A01/B04-compatible run_result.json and events.jsonl into ``.g02_runs``."""
    run_dir = workspace / ".g02_runs" / f"{run_id}__{attempt_id}"
    run_dir.mkdir(parents=True, exist_ok=True)

    prepared_at = _iso(start_offset)
    started_at = _iso(start_offset + queue_seconds)
    finished_at = _iso(start_offset + queue_seconds + exec_seconds)

    events = [
        {"seq": 1, "run_id": run_id, "attempt_id": attempt_id, "task_id": step_id,
         "event": "PREPARED", "at": prepared_at, "values": {"to": "PREPARED"}},
        {"seq": 2, "run_id": run_id, "attempt_id": attempt_id, "task_id": step_id,
         "event": "STATE_TRANSITION", "at": started_at, "values": {"to": "RUNNING"}},
        {"seq": 3, "run_id": run_id, "attempt_id": attempt_id, "task_id": step_id,
         "event": "STATE_TRANSITION", "at": finished_at,
         "values": {"to": status, "reason_code": error_code}},
    ]
    (run_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
        encoding="utf-8",
    )

    client_report: dict[str, Any] = {
        "schema": "agenthub.client-report/1",
        "reported_model": model_id,
        "requested_model": model_id,
    }
    if usage is not None:
        client_report["usage"] = usage

    run_result = {
        "schema": "agenthub.antigravity.run-result/2",
        "run_id": run_id,
        "attempt_id": attempt_id,
        "client_id": client_id,
        "task_id": step_id,
        "final_status": status,
        "duration_seconds": round(exec_seconds, 4),
        "poll_count": poll_count,
        "role": role,
        "collect_artifacts": {
            "attempt_id": attempt_id,
            "step_id": step_id,
            "requested_model": model_id,
            "model_id": model_id,
            "status": status,
            "client_report": client_report,
        },
    }
    path = run_dir / "run_result.json"
    path.write_text(json.dumps(run_result, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def apply_scenario_solution(scenario_id: str, workspace: Path, *, part: str = "all") -> list[str]:
    """Deterministic fake worker file synthesis for each of the 10 scenarios."""
    written: list[str] = []

    def put(rel: str, content: str) -> None:
        target = workspace / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        written.append(rel)

    if scenario_id == "S01_single_file_simple_edit":
        put("src/math_utils.py", (
            "def add(a, b):\n    return a + b\n\n"
            "def sub(a, b):\n    return a - b\n\n"
            "def clamp(value, low, high):\n"
            "    if low > high:\n"
            "        raise ValueError('low must be <= high')\n"
            "    return max(low, min(high, value))\n"
        ))

    elif scenario_id == "S02_single_module_bugfix":
        put("src/paginator.py", (
            "def paginate(items, page, page_size):\n"
            "    if page < 1 or page_size <= 0:\n"
            "        raise ValueError('invalid pagination args')\n"
            "    start = (page - 1) * page_size\n"
            "    return list(items[start:start + page_size])\n"
        ))

    elif scenario_id == "S03_multi_module_parallel":
        if part in ("all", "parser"):
            put("src/parser_mod.py", (
                "def parse_kv(text: str) -> dict:\n"
                "    out = {}\n"
                "    for line in text.splitlines():\n"
                "        line = line.strip()\n"
                "        if not line or '=' not in line:\n"
                "            continue\n"
                "        k, v = line.split('=', 1)\n"
                "        out[k.strip()] = v.strip()\n"
                "    return out\n"
            ))
            put("tests/test_parser_mod.py", (
                "import sys, unittest\nfrom pathlib import Path\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                "from parser_mod import parse_kv\n\n"
                "class TestParserMod(unittest.TestCase):\n"
                "    def test_basic(self):\n        self.assertEqual(parse_kv('a=1\\nb=2'), {'a': '1', 'b': '2'})\n"
                "    def test_blank_and_bad(self):\n        self.assertEqual(parse_kv('\\nnoop\\n x = y '), {'x': 'y'})\n"
                "    def test_empty(self):\n        self.assertEqual(parse_kv(''), {})\n"
            ))
        if part in ("all", "formatter"):
            put("src/formatter_mod.py", (
                "def format_table(rows: list) -> str:\n"
                "    return '\\n'.join(' | '.join(str(c) for c in r) for r in rows)\n"
            ))
            put("tests/test_formatter_mod.py", (
                "import sys, unittest\nfrom pathlib import Path\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                "from formatter_mod import format_table\n\n"
                "class TestFormatterMod(unittest.TestCase):\n"
                "    def test_rows(self):\n        self.assertEqual(format_table([['a', 1], ['b', 2]]), 'a | 1\\nb | 2')\n"
                "    def test_empty(self):\n        self.assertEqual(format_table([]), '')\n"
                "    def test_single(self):\n        self.assertEqual(format_table([['x']]), 'x')\n"
            ))
        if part in ("all", "validator"):
            put("src/validator_mod.py", (
                "def validate_email(addr: str) -> bool:\n"
                "    if not isinstance(addr, str) or addr.count('@') != 1:\n"
                "        return False\n"
                "    local, domain = addr.split('@')\n"
                "    return bool(local) and '.' in domain and not domain.startswith('.')\n"
            ))
            put("tests/test_validator_mod.py", (
                "import sys, unittest\nfrom pathlib import Path\n"
                "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                "from validator_mod import validate_email\n\n"
                "class TestValidatorMod(unittest.TestCase):\n"
                "    def test_valid(self):\n        self.assertTrue(validate_email('user@example.com'))\n"
                "    def test_missing_at(self):\n        self.assertFalse(validate_email('user.example.com'))\n"
                "    def test_bad_domain(self):\n        self.assertFalse(validate_email('user@.bad'))\n"
            ))

    elif scenario_id == "S04_bulk_test_generation":
        cases = []
        for idx in range(1, 21):
            sample = f"item-{idx}-测试"
            cases.append(
                f"    def test_roundtrip_{idx:02d}(self):\n"
                f"        frame = encode_frame({sample!r})\n"
                f"        self.assertEqual(decode_frame(frame), {sample!r})\n"
            )
        put("tests/test_codec.py", (
            "import sys, unittest\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from codec import encode_frame, decode_frame\n\n"
            "class TestCodecBulk(unittest.TestCase):\n"
            "    def test_empty_roundtrip(self):\n        self.assertEqual(decode_frame(encode_frame('')), '')\n"
            "    def test_non_str_encode(self):\n"
            "        with self.assertRaises(ValueError):\n            encode_frame(123)\n"
            "    def test_missing_colon(self):\n"
            "        with self.assertRaises(ValueError):\n            decode_frame('abc')\n"
            "    def test_length_mismatch(self):\n"
            "        with self.assertRaises(ValueError):\n            decode_frame('5:ab')\n"
            + "".join(cases)
        ))

    elif scenario_id == "S05_worker_auth_failure":
        put("src/slug.py", (
            "import re\n\n"
            "def slugify(text: str) -> str:\n"
            "    if not isinstance(text, str):\n"
            "        raise ValueError('text must be str')\n"
            "    cleaned = re.sub(r'[^a-zA-Z0-9]+', '-', text.strip().lower()).strip('-')\n"
            "    return cleaned\n"
        ))
        put("tests/test_slug.py", (
            "import sys, unittest\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from slug import slugify\n\n"
            "class TestSlug(unittest.TestCase):\n"
            "    def test_basic(self):\n        self.assertEqual(slugify('Hello World!'), 'hello-world')\n"
            "    def test_trim(self):\n        self.assertEqual(slugify('  --A B--  '), 'a-b')\n"
            "    def test_empty(self):\n        self.assertEqual(slugify(''), '')\n"
            "    def test_invalid(self):\n"
            "        with self.assertRaises(ValueError):\n            slugify(None)\n"
        ))

    elif scenario_id == "S06_worker_timeout":
        put("src/rate_norm.py", (
            "def normalize_rates(values: list) -> list:\n"
            "    if not values or any(v < 0 for v in values):\n"
            "        raise ValueError('values must be non-empty and non-negative')\n"
            "    total = sum(values)\n"
            "    if total == 0:\n"
            "        return [0.0 for _ in values]\n"
            "    return [round(v / total, 6) for v in values]\n"
        ))
        put("tests/test_rate_norm.py", (
            "import sys, unittest\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from rate_norm import normalize_rates\n\n"
            "class TestRateNorm(unittest.TestCase):\n"
            "    def test_basic(self):\n        self.assertEqual(normalize_rates([1, 3]), [0.25, 0.75])\n"
            "    def test_zeros(self):\n        self.assertEqual(normalize_rates([0, 0]), [0.0, 0.0])\n"
            "    def test_empty(self):\n"
            "        with self.assertRaises(ValueError):\n            normalize_rates([])\n"
            "    def test_negative(self):\n"
            "        with self.assertRaises(ValueError):\n            normalize_rates([1, -1])\n"
        ))

    elif scenario_id == "S07_codex_unavailable_fallback":
        put("src/summary_stats.py", (
            "def summarize_numbers(nums: list) -> dict:\n"
            "    if not nums:\n"
            "        raise ValueError('empty list')\n"
            "    return {'min': min(nums), 'max': max(nums), 'mean': sum(nums) / len(nums), 'count': len(nums)}\n"
        ))
        put("tests/test_summary_stats.py", (
            "import sys, unittest\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from summary_stats import summarize_numbers\n\n"
            "class TestSummaryStats(unittest.TestCase):\n"
            "    def test_basic(self):\n        self.assertEqual(summarize_numbers([2, 4, 6]), {'min': 2, 'max': 6, 'mean': 4.0, 'count': 3})\n"
            "    def test_single(self):\n        self.assertEqual(summarize_numbers([5])['mean'], 5.0)\n"
            "    def test_neg(self):\n        self.assertEqual(summarize_numbers([-2, 2])['mean'], 0.0)\n"
            "    def test_min_max(self):\n        res = summarize_numbers([10, 1, 5])\n        self.assertEqual((res['min'], res['max']), (1, 10))\n"
            "    def test_empty(self):\n"
            "        with self.assertRaises(ValueError):\n            summarize_numbers([])\n"
        ))

    elif scenario_id == "S08_multi_project_concurrent":
        for proj, fn in (("alpha", "alpha_op"), ("beta", "beta_op"), ("gamma", "gamma_op")):
            if part not in ("all", proj):
                continue
            put(f"{proj}/src/{proj}_mod.py", f"def {fn}(x: int) -> int:\n    return x + 1\n")
            put(
                f"{proj}/tests/test_{proj}.py",
                f"import sys, unittest\nfrom pathlib import Path\n"
                f"sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
                f"from {proj}_mod import {fn}\n\n"
                f"class Test_{proj}(unittest.TestCase):\n"
                f"    def test_one(self):\n        self.assertEqual({fn}(1), 2)\n"
                f"    def test_zero(self):\n        self.assertEqual({fn}(0), 1)\n",
            )

    elif scenario_id == "S09_long_session_resume":
        put("src/checkpoint_merge.py", (
            "def merge_configs(base: dict, override: dict) -> dict:\n"
            "    out = dict(base)\n"
            "    for k, v in override.items():\n"
            "        if isinstance(v, dict) and isinstance(out.get(k), dict):\n"
            "            out[k] = merge_configs(out[k], v)\n"
            "        else:\n"
            "            out[k] = v\n"
            "    return out\n"
        ))
        put("tests/test_checkpoint_merge.py", (
            "import sys, unittest\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n"
            "from checkpoint_merge import merge_configs\n\n"
            "class TestCheckpointMerge(unittest.TestCase):\n"
            "    def test_shallow(self):\n        self.assertEqual(merge_configs({'a': 1}, {'b': 2}), {'a': 1, 'b': 2})\n"
            "    def test_override(self):\n        self.assertEqual(merge_configs({'a': 1}, {'a': 9}), {'a': 9})\n"
            "    def test_nested(self):\n        self.assertEqual(merge_configs({'n': {'x': 1, 'y': 2}}, {'n': {'y': 9}}), {'n': {'x': 1, 'y': 9}})\n"
            "    def test_non_mutating(self):\n        b = {'n': {'x': 1}}\n        merge_configs(b, {'n': {'x': 2}})\n        self.assertEqual(b['n']['x'], 1)\n"
            "    def test_replace_dict_with_scalar(self):\n        self.assertEqual(merge_configs({'a': {'x': 1}}, {'a': 5}), {'a': 5})\n"
        ))

    elif scenario_id == "S10_offline_deterministic":
        manifest = {}
        for rel in ("src/offline_target.py", "tests/test_offline_target.py"):
            p = workspace / rel
            if p.is_file():
                manifest[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        put("results/checksum_manifest.json", json.dumps(manifest, indent=2, sort_keys=True))

    return written
