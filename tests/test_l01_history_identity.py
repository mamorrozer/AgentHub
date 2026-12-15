# -*- coding: utf-8 -*-
"""R17-C02 / B07-F9: L01 history and export must stay bound to the original task id.

The history file name is a storage detail, never an identity.  Distinct complete
task ids must not share a history or export file, and every read/export/verify
path must reject entries or export documents whose original ``task_id`` differs
from the one requested by the caller.

Regression coverage:
- path collision (``T/A`` vs ``T_A``, long ids with different prefixes/suffixes)
- legacy readable history (old readable file, explicit task_id guard)
- ambiguous legacy files (read refuses, no silent cross-task merge)
- tampered task_id inside a history line / export document
- special characters in valid task ids
- cross-task export with an explicit output path
- old history data is preserved on disk (append-only, never deleted)
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT, ROOT / "src"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

_TEST_DATA_ROOT = tempfile.mkdtemp(prefix="r17-c02-history-data-")
os.environ["AGENTHUB_DATA_ROOT_MODE"] = "test"
os.environ["AGENTHUB_TEST_DATA_ROOT"] = _TEST_DATA_ROOT

from agenthub_workers.ids import ID_RE  # noqa: E402
from l01 import history  # noqa: E402


def _result(task_id: str, run_id: str, attempt_id: str, artifact: str, content: str | None = None) -> dict:
    digest = hashlib.sha256((content if content is not None else artifact).encode("utf-8")).hexdigest()
    return {
        "schema": "agenthub.worker-result/1",
        "task_id": task_id,
        "plan_id": "P",
        "step_id": "S",
        "run_id": run_id,
        "attempt_id": attempt_id,
        "client_id": "codex-deep",
        "status": "RESULT_READY",
        "reason_code": "OK",
        "artifacts": [{"path": artifact, "sha256": digest, "bytes": len(content or artifact)}],
        "usage": {},
        "requested_model": "m",
        "reported_model": "m",
        "result_at": "2026-01-01T00:00:00Z",
    }


def _legacy_entry(task_id: str, run_id: str, artifact: str) -> dict:
    entry = _result(task_id, run_id, "A1", artifact)
    return {
        "schema": history.HISTORY_SCHEMA,
        "task_id": task_id,
        "run_id": run_id,
        "attempt_id": "A1",
        "status": "RESULT_READY",
        "requested_model": "m",
        "reported_model": "m",
        "session_id": None,
        "artifacts": entry["artifacts"],
        "result_sha256": "legacy-hash",
        "recorded_at": entry["result_at"],
    }


def _legacy_stem(task_id: str) -> str:
    import re
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", task_id.strip()).strip("._-")
    return cleaned[:120]


class HistoryIdentityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Path(tempfile.mkdtemp(prefix="r17-c02-history-proj-"))

    def _artifact(self, name: str, content: str) -> None:
        target = self.project / name
        target.write_text(content, encoding="utf-8")

    # --- requirement 1 & 6: distinct complete ids never share a history file ---
    def test_distinct_valid_ids_get_distinct_history_and_export_paths(self) -> None:
        for first, second in (("T/A", "T_A"), ("T.1", "T-1"),
                              ("A" * 100 + "X", "A" * 100 + "Y"),
                              ("T/a-b.c", "T_a.b-c")):
            with self.subTest(first=first, second=second):
                self.assertTrue(ID_RE.fullmatch(first), first)
                self.assertTrue(ID_RE.fullmatch(second), second)
                self.assertNotEqual(history.history_path(self.project, first),
                                    history.history_path(self.project, second))
                self.assertNotEqual(history.export_path(self.project, first),
                                    history.export_path(self.project, second))

    def test_colliding_ids_do_not_mix_history_and_export(self) -> None:
        self._artifact("a.txt", "A")
        self._artifact("b.txt", "B")
        history.append_history(self.project, _result("T/A", "R-A", "A1", "a.txt", "A"))
        history.append_history(self.project, _result("T_A", "R-B", "B1", "b.txt", "B"))

        slash_entries = history.read_history(self.project, "T/A")
        under_entries = history.read_history(self.project, "T_A")
        self.assertEqual([(e["task_id"], e["run_id"]) for e in slash_entries], [("T/A", "R-A")])
        self.assertEqual([(e["task_id"], e["run_id"]) for e in under_entries], [("T_A", "R-B")])

        slash_export = history.export_task(self.project, "T/A")
        under_export = history.export_task(self.project, "T_A")
        self.assertEqual(slash_export["attempt_count"], 1)
        self.assertEqual(under_export["attempt_count"], 1)
        self.assertEqual(slash_export["latest_attempt"]["task_id"], "T/A")
        self.assertEqual(under_export["latest_attempt"]["task_id"], "T_A")
        self.assertTrue(history.verify_export(self.project, "T/A")["ok"])
        self.assertTrue(history.verify_export(self.project, "T_A")["ok"])

    # --- requirement 6: special characters in valid ids stay distinct ---
    def test_special_character_ids_are_supported_and_isolated(self) -> None:
        ids = ("T/a-b.c", "T_a.b-c", "T/A/B", "T_A_B")
        for i, task_id in enumerate(ids):
            self._artifact(f"special-{i}.txt", task_id)
            history.append_history(self.project,
                                   _result(task_id, f"R-{i}", f"A-{i}", f"special-{i}.txt"))
        paths = [history.history_path(self.project, tid) for tid in ids]
        self.assertEqual(len(paths), len(set(paths)))
        for i, task_id in enumerate(ids):
            entries = history.read_history(self.project, task_id)
            self.assertEqual([e["task_id"] for e in entries], [task_id])
            self.assertEqual(entries[0]["run_id"], f"R-{i}")

    # --- requirement 3 & 6: read/export/verify reject tampered task_id ---
    def test_tampered_history_task_id_is_rejected(self) -> None:
        self._artifact("a.txt", "A")
        history.append_history(self.project, _result("T_A", "R-B", "B1", "a.txt", "A"))
        target = history.history_path(self.project, "T_A")
        doc = json.loads(target.read_text(encoding="utf-8").strip())
        doc["task_id"] = "T/A"
        target.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")

        with self.assertRaises(history.HistoryIdentityError):
            history.read_history(self.project, "T_A")
        with self.assertRaises(history.HistoryIdentityError):
            history.export_task(self.project, "T_A")

    def test_cross_task_export_with_explicit_path_is_rejected(self) -> None:
        self._artifact("a.txt", "A")
        self._artifact("b.txt", "B")
        history.append_history(self.project, _result("T/A", "R-A", "A1", "a.txt", "A"))
        history.append_history(self.project, _result("T_A", "R-B", "B1", "b.txt", "B"))

        # A custom output path is allowed, but verify must bind the document to
        # the task_id passed by the caller instead of trusting its claims.
        wrong_target = self.project / "cross-task-export.json"
        cross_export = history.export_task(self.project, "T/A", out_path=wrong_target)
        self.assertEqual(cross_export["task_id"], "T/A")
        self.assertTrue(wrong_target.is_file())
        checked = history.verify_export(self.project, "T_A", target_export_path=wrong_target)
        self.assertFalse(checked["ok"])
        self.assertIn("EXPORT_TASK_ID_MISMATCH", checked["errors"])
        with self.assertRaises(history.HistoryIdentityError):
            history.export_task(self.project, "T_A", out_path=wrong_target)

        export = history.export_task(self.project, "T_A")
        export["task_id"] = "T/A"
        export.pop("export_sha256", None)
        export["export_sha256"] = history._canonical_sha256(
            {k: v for k, v in export.items() if k not in {"export_sha256", "export_path"}})
        Path(export["export_path"]).write_text(json.dumps(export, ensure_ascii=False), encoding="utf-8")
        checked = history.verify_export(self.project, "T_A")
        self.assertFalse(checked["ok"])
        self.assertIn("EXPORT_TASK_ID_MISMATCH", checked["errors"])

    def test_verify_rejects_foreign_export_document(self) -> None:
        self._artifact("a.txt", "A")
        history.append_history(self.project, _result("T/A", "R-A", "A1", "a.txt", "A"))
        own = history.export_task(self.project, "T/A")
        foreign = Path(own["export_path"]).with_name("foreign.json")
        foreign.write_text(json.dumps(own, ensure_ascii=False), encoding="utf-8")

        checked = history.verify_export(self.project, "T_A", target_export_path=foreign)
        self.assertFalse(checked["ok"])
        self.assertIn("EXPORT_TASK_ID_MISMATCH", checked["errors"])

    # --- requirement 4: legacy readable history, ambiguity refused ---
    def test_legacy_readable_history_is_still_loaded_with_identity_check(self) -> None:
        self._artifact("legacy.txt", "legacy")
        legacy_path = (self.project / ".agenthub_personal" / "l01" / "history" /
                       f"{_legacy_stem('TASK-LEGACY')}.jsonl")
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_text(
            json.dumps(_legacy_entry("TASK-LEGACY", "R-LEGACY", "legacy.txt"),
                       ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")

        entries = history.read_history(self.project, "TASK-LEGACY")
        self.assertEqual([(e["task_id"], e["run_id"]) for e in entries],
                         [("TASK-LEGACY", "R-LEGACY")])
        # Reading must not delete or rewrite legacy data.
        self.assertEqual(legacy_path.read_text(encoding="utf-8").count("\n"), 1)

    def test_ambiguous_legacy_history_is_refused(self) -> None:
        """Two raw ids folding to one legacy stem make ownership ambiguous."""
        self._artifact("legacy.txt", "legacy")
        # TASK/LEGACY and TASK_LEGACY both fold to TASK_LEGACY under the old
        # sanitizer.  A legacy file alone cannot prove which raw id owns it.
        legacy_path = (self.project / ".agenthub_personal" / "l01" / "history" /
                       f"{_legacy_stem('TASK/LEGACY')}.jsonl")
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_text(
            json.dumps(_legacy_entry("TASK_LEGACY", "R-LEGACY", "legacy.txt"),
                       ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")

        # The entry names neither "TASK/LEGACY" nor "TASK_LEGACY" as the caller
        # might expect: reading under the slash id must refuse rather than adopt
        # a file whose raw owner cannot be proven.
        with self.assertRaises(history.HistoryIdentityError):
            history.read_history(self.project, "TASK/LEGACY")

        # Even when one entry happens to name TASK_LEGACY, the slash id must not
        # silently consume that file: its own hashed history path is separate.
        entries = history.read_history(self.project, "TASK_LEGACY")
        self.assertEqual([e["task_id"] for e in entries], ["TASK_LEGACY"])

    # --- requirement 5: old history data is preserved ---
    def test_old_history_data_is_not_deleted(self) -> None:
        self._artifact("a.txt", "A")
        self._artifact("b.txt", "B")
        history.append_history(self.project, _result("T/A", "R-A", "A1", "a.txt", "A"))
        old_path = history.history_path(self.project, "T/A")
        old_bytes = old_path.read_bytes()
        history.append_history(self.project, _result("T_A", "R-B", "B1", "b.txt", "B"))

        self.assertTrue(old_path.is_file())
        self.assertEqual(old_path.read_bytes(), old_bytes)
        self.assertEqual([e["task_id"] for e in history.read_history(self.project, "T/A")], ["T/A"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
