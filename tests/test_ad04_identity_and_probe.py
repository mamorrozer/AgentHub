# -*- coding: utf-8 -*-
"""AD04 回归：身份可校验性（F-02）与探针目录（F-01）。

F-02 的契约：``source_digest`` 缺失、为空、类型不对、格式非法时**必须 fail-closed**。
「没有记录值」不能解释成「没有漂移」——否则把 VERSION.json 的该字段清空，
所有源码篡改都会静默通过。

F-01 的契约：``probe-c`` 的编译产物不得写进程序根。程序根只读是产品承诺，
诊断产物写进去会让 source_digest 漂移、doctor 报 SOURCE_MODIFIED。

两个契约都在这里用真实调用验证，不 mock 掉被测逻辑本身。
"""
from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

from agenthub_runtime import handshake, switch, version


def _write_manifest(root: Path, **overrides) -> Path:
    """写一份最小可用 VERSION.json，返回路径。"""
    doc = {
        "schema": "agenthub.release/1",
        "product": "AgentHub",
        "version": "0.0.0-test",
        "channel": "preview",
        "build_id": "test",
        "source_digest": "sha256:" + "0" * 64,
        "source_file_count": 1,
        "components": {},
        "compatibility": {"refuse_channels": []},
    }
    doc.update(overrides)
    path = root / "VERSION.json"
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


class DigestProblemTests(unittest.TestCase):
    """digest_problem 是单一事实源，六种输入逐一验证。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="ad04_digest_")
        self.root = Path(self._tmp)
        self.root.joinpath("a.py").write_text("# source\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _manifest(self, **overrides):
        _write_manifest(self.root, **overrides)
        return version.load_manifest(self.root)

    def test_01_valid_digest_has_no_problem(self):
        digest = version.source_digest(self.root)["sha256"]
        manifest = self._manifest(source_digest=digest)
        self.assertIsNone(version.digest_problem(manifest))

    def test_02_empty_string_is_a_problem(self):
        manifest = self._manifest(source_digest="")
        self.assertTrue(version.digest_problem(manifest))

    def test_03_whitespace_only_is_a_problem(self):
        manifest = self._manifest(source_digest="   ")
        self.assertTrue(version.digest_problem(manifest))

    def test_04_missing_field_is_a_problem(self):
        _write_manifest(self.root)
        raw = json.loads((self.root / "VERSION.json").read_text(encoding="utf-8"))
        raw.pop("source_digest")
        (self.root / "VERSION.json").write_text(json.dumps(raw), encoding="utf-8")
        self.assertTrue(version.digest_problem(version.load_manifest(self.root)))

    def test_05_wrong_type_is_a_problem(self):
        manifest = self._manifest(source_digest=12345)
        problem = version.digest_problem(manifest)
        self.assertTrue(problem)
        self.assertIn("类型", problem)

    def test_06_bad_format_is_a_problem(self):
        for bad in ("sha256:xyz", "md5:" + "a" * 64, "sha256:" + "g" * 64,
                    "sha256:" + "a" * 63):
            with self.subTest(value=bad):
                manifest = self._manifest(source_digest=bad)
                self.assertTrue(version.digest_problem(manifest))

    def test_07_missing_manifest_is_a_problem(self):
        manifest = version.load_manifest(self.root)  # 没有 VERSION.json
        self.assertTrue(version.digest_problem(manifest))


class SwitchIdentityTests(unittest.TestCase):
    """register / activate 在身份不可校验时必须拒绝，且结构化输出。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="ad04_switch_")
        self.root = Path(self._tmp) / "app"
        self.root.mkdir()
        self.root.joinpath("agenthub_runtime").mkdir()
        self.root.joinpath("agenthub_runtime", "version.py").write_text("# src\n", encoding="utf-8")
        self.selector = Path(self._tmp) / "sel"
        self.selector.mkdir()
        self._env = mock.patch.dict("os.environ",
                                    {"AGENTHUB_RUNTIME_SELECTOR": str(self.selector)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _good_manifest(self):
        digest = version.source_digest(self.root)["sha256"]
        _write_manifest(self.root, source_digest=digest, channel="preview")

    def test_08_describe_marks_drift_for_empty_digest(self):
        _write_manifest(self.root, source_digest="")
        rec = switch.describe(self.root, allow_weak=True)
        self.assertTrue(rec["drift"])
        self.assertTrue(rec.get("identity_problem"))

    def test_09_register_refuses_invalid_identity(self):
        _write_manifest(self.root, source_digest="")
        with self.assertRaises(ValueError) as ctx:
            switch.register("dev", self.root)
        self.assertIn("身份无效", str(ctx.exception))

    def test_10_register_accepts_valid_identity(self):
        self._good_manifest()
        rec = switch.register("dev", self.root)
        self.assertFalse(rec["drift"])
        self.assertIsNone(rec.get("identity_problem"))

    def test_11_activate_refuses_empty_digest_with_structured_error(self):
        self._good_manifest()
        switch.register("dev", self.root)
        # 注册后再把摘要清空
        doc = json.loads((self.root / "VERSION.json").read_text(encoding="utf-8"))
        doc["source_digest"] = ""
        (self.root / "VERSION.json").write_text(json.dumps(doc), encoding="utf-8")

        from agenthub_runtime import cli as cli_mod
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli_mod.main(["switch", "activate", "--profile", "dev",
                               "--app-root", str(self.root)])
        self.assertEqual(2, rc)
        payload = json.loads(out.getvalue())
        self.assertEqual("SWITCH_REFUSED", payload["error"]["code"])
        self.assertIn("身份不可校验", payload["error"]["message"])
        self.assertNotIn("Traceback", out.getvalue() + err.getvalue())

    def test_12_activate_refuses_real_drift(self):
        self._good_manifest()
        switch.register("dev", self.root)
        self.root.joinpath("agenthub_runtime", "version.py").write_text("# tampered\n", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            switch.activate("dev", self.root)
        self.assertIn("源码已漂移", str(ctx.exception))

    def test_13_activate_does_not_write_pointer_on_refusal(self):
        self._good_manifest()
        switch.register("dev", self.root)
        pointer = switch.pointer_path(self.root)
        before = pointer.read_bytes() if pointer.is_file() else None
        doc = json.loads((self.root / "VERSION.json").read_text(encoding="utf-8"))
        doc["source_digest"] = ""
        (self.root / "VERSION.json").write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(ValueError):
            switch.activate("dev", self.root)
        after = pointer.read_bytes() if pointer.is_file() else None
        self.assertEqual(before, after, "拒绝后不得改写 selector 指针")


class DoctorIdentityTests(unittest.TestCase):
    """doctor 对不可校验的身份不能静默跳过。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="ad04_doctor_")
        self.root = Path(self._tmp)
        self.root.joinpath("a.py").write_text("# src\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _hello_codes(self, **manifest_overrides):
        _write_manifest(self.root, **manifest_overrides)
        with mock.patch.object(version, "APP_ROOT", self.root):
            doc = handshake.hello(None)
        return {i["code"] for i in doc.get("issues", [])}

    def test_14_doctor_flags_empty_digest(self):
        codes = self._hello_codes(source_digest="")
        self.assertIn("SOURCE_DIGEST_INVALID", codes)

    def test_15_doctor_flags_bad_format(self):
        codes = self._hello_codes(source_digest="sha256:short")
        self.assertIn("SOURCE_DIGEST_INVALID", codes)

    def test_16_doctor_flags_source_modified(self):
        codes = self._hello_codes(source_digest="sha256:" + "0" * 64)
        self.assertIn("SOURCE_MODIFIED", codes)


class ProbeDirectoryTests(unittest.TestCase):
    """probe-c 不得写程序根。"""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="ad04_probe_")
        self.root = Path(self._tmp) / "app"
        self.root.mkdir()

    def tearDown(self):
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _run_probe(self, target: str):
        from agenthub_onboarding import cli as onboarding_cli
        out = io.StringIO()
        captured = {}

        def fake_probe(path, compiler=None):
            captured["target"] = Path(path)
            return {"schema": "test", "target": str(path), "verified": True}

        with mock.patch.object(onboarding_cli.cprobe, "probe", side_effect=fake_probe):
            with contextlib.redirect_stdout(out):
                rc = onboarding_cli.cmd_probe_c(
                    Namespace(root=str(self.root), target=target, compiler=""))
        return rc, out.getvalue(), captured.get("target")

    def test_17_default_target_is_outside_product_root(self):
        rc, out, target = self._run_probe("")
        self.assertEqual(0, rc)
        self.assertIsNotNone(target)
        try:
            Path(target).resolve().relative_to(self.root.resolve())
            inside = True
        except (OSError, ValueError):
            inside = False
        self.assertFalse(inside, "默认 target 落进了程序根：%s" % target)

    def test_18_explicit_product_root_target_is_refused(self):
        bad = str(self.root / "tools" / "af04_cprobe")
        rc, out, target = self._run_probe(bad)
        self.assertEqual(2, rc, "程序根内的显式 target 必须拒绝")
        self.assertIsNone(target, "被拒绝时不得调用 probe")
        payload = json.loads(out)
        self.assertEqual("PROGRAM_ROOT_WRITE", payload["refused"])

    def test_19_explicit_outside_target_is_allowed(self):
        outside = str(Path(self._tmp) / "outside_probe")
        rc, out, target = self._run_probe(outside)
        self.assertEqual(0, rc)
        self.assertEqual(Path(outside).resolve(), Path(target).resolve())


if __name__ == "__main__":
    unittest.main(verbosity=2)
