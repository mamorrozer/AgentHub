# -*- coding: utf-8 -*-
"""客户端输出解析器测试：使用合成离线夹具。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import _test_support as support

parsers = support.parsers


def _doubao(**overrides):
    obj = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": "sess-doubao-1",
        "model": "seed-lite-7b",
        "result": {"type": "text", "content": '{"answer":42}'},
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    obj.update(overrides)
    return json.dumps(obj, ensure_ascii=False)


def _jsonl(*events):
    return "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)


def _text_event(session="ses-1", text="hello", model="mimo-v2.6-flash-free"):
    return {"type": "text", "sessionID": session,
            "part": {"type": "text", "text": text, "model": model}}


def _finish_event(session="ses-1", reason="stop", model="mimo-v2.6-flash-free"):
    return {"type": "step_finish", "sessionID": session,
            "part": {"type": "step-finish", "reason": reason, "model": model,
                     "tokens": {"input": 3, "output": 2}}}


class TestDoubaoParser(unittest.TestCase):
    def test_valid_result_json(self):
        result = parsers.parse_doubao_stdout(
            _doubao(), expected_session="sess-doubao-1",
            expected_model="seed-lite-7b")
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason_code"], "OK")
        self.assertEqual(result["session_id"], "sess-doubao-1")
        self.assertEqual(result["model_id"], "seed-lite-7b")
        self.assertIn('"answer":42', result["text"])
        self.assertEqual(result["client_report"]["protocol"], "doubao-json")
        self.assertEqual(result["stop_reason"], "result")
        self.assertEqual(result["event_count"], 1)

    def _assert_rejected(self, text, reason_code, **kwargs):
        result = parsers.parse_doubao_stdout(text, **kwargs)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason_code"], reason_code, result)
        return result

    def test_no_json_object_rejected(self):
        self._assert_rejected("not json at all\n", "INVALID_JSON")

    def test_missing_session_rejected(self):
        self._assert_rejected(_doubao(session_id=None), "SESSION_MISSING")

    def test_is_error_true_rejected(self):
        self._assert_rejected(_doubao(is_error=True), "CLIENT_ERROR_EVENT")

    def test_error_subtype_rejected(self):
        self._assert_rejected(_doubao(subtype="error"), "CLIENT_ERROR_EVENT")

    def test_multiple_result_objects_rejected(self):
        self._assert_rejected(_doubao() + "\n" + _doubao(), "INVALID_EVENT")

    def test_session_mismatch_rejected(self):
        self._assert_rejected(_doubao(), "SESSION_MISMATCH",
                              expected_session="sess-other")

    def test_task_id_mismatch_rejected(self):
        text = _doubao(result={"task_id": "T-OTHER", "content": "ok"})
        self._assert_rejected(text, "CLIENT_RESULT_TASK_MISMATCH",
                              expected_task_id="T-EXPECTED")

    def test_nested_task_id_match_accepted(self):
        text = _doubao(result={"task_id": "T-EXPECTED", "content": "ok"})
        result = parsers.parse_doubao_stdout(text, expected_task_id="T-EXPECTED")
        self.assertTrue(result["ok"])

    def test_empty_result_text_rejected(self):
        self._assert_rejected(_doubao(result={"content": ""}), "INVALID_EVENT")

    def test_tool_calls_rejected_by_default(self):
        text = _doubao(tool_calls=[{"name": "Write", "input": {"file_path": "x"}}])
        self._assert_rejected(text, "UNEXPECTED_TOOL_EVENT")

    def test_unscoped_tool_name_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = _doubao(tool_calls=[{"name": "Read", "input": {"file_path": tmp}}])
            self._assert_rejected(text, "UNEXPECTED_TOOL_EVENT",
                                  allow_file_tools=True, expected_cwd=tmp)

    def test_tool_path_outside_work_dir_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            outside = Path(tmp) / "outside" / "artifact.json"
            text = _doubao(tool_calls=[
                {"name": "Write", "input": {"file_path": str(outside)}}])
            self._assert_rejected(text, "TOOL_SCOPE_VIOLATION",
                                  allow_file_tools=True, expected_cwd=str(work))

    def test_report_only_rejects_ambiguous_or_other_destinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def write(path):
                return [{"name": "Write", "input": {"file_path": str(path)}}]
            allowed = write(root / "outputs" / "artifact.json")
            self._assert_rejected(_doubao(tool_calls=[], toolCalls=allowed),
                                  "UNEXPECTED_TOOL_EVENT")
            options = dict(allow_file_tools=True, expected_cwd=tmp)
            self._assert_rejected(_doubao(tool_calls=allowed, toolCalls=allowed),
                                  "UNEXPECTED_TOOL_EVENT", **options)
            for path in ("outputs/artifact.json", root / "other.json",
                         root / "sub" / ".." / "outputs" / "artifact.json"):
                self._assert_rejected(_doubao(tool_calls=write(path)),
                                      "TOOL_SCOPE_VIOLATION", **options)

    def test_scoped_tool_call_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "work"
            work.mkdir()
            inside = work / "outputs" / "artifact.json"
            text = _doubao(tool_calls=[
                {"name": "Write", "input": {"file_path": str(inside)}}])
            result = parsers.parse_doubao_stdout(
                text, allow_file_tools=True, expected_cwd=str(work))
            self.assertTrue(result["ok"])
            self.assertEqual(result["client_report"]["tool_calls"][0]["name"], "Write")


class TestOpenCodeParser(unittest.TestCase):
    def test_valid_jsonl_stream(self):
        text = _jsonl(_text_event(text="hello "), _text_event(text="world"),
                      _finish_event())
        result = parsers.parse_opencode_stream(
            text, expected_session="ses-1", expected_model="mimo-v2.6-flash-free")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["reason_code"], "OK")
        self.assertEqual(result["session_id"], "ses-1")
        self.assertEqual(result["text"], "hello world")
        self.assertEqual(result["stop_reason"], "stop")
        self.assertEqual(result["event_count"], 3)
        self.assertEqual(result["usage"], {"input": 3, "output": 2})
        self.assertEqual(result["client_report"]["protocol"], "opencode-jsonl")

    def _assert_rejected(self, text, reason_code, **kwargs):
        result = parsers.parse_opencode_stream(text, **kwargs)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason_code"], reason_code, result)
        return result

    def test_error_event_rejected(self):
        text = _jsonl({"type": "error", "sessionID": "ses-1",
                       "part": {"type": "error"}})
        self._assert_rejected(text, "CLIENT_ERROR_EVENT")

    def test_step_finish_error_reason_rejected(self):
        self._assert_rejected(_jsonl(_finish_event(reason="error")),
                              "CLIENT_ERROR_EVENT")

    def test_step_finish_tool_calls_reason_rejected(self):
        self._assert_rejected(_jsonl(_finish_event(reason="tool-calls")),
                              "UNEXPECTED_TOOL_EVENT")

    def test_tool_event_rejected(self):
        text = _jsonl({"type": "tool", "sessionID": "ses-1",
                       "part": {"type": "tool"}})
        self._assert_rejected(text, "UNEXPECTED_TOOL_EVENT")

    def test_missing_session_rejected(self):
        text = _jsonl(_text_event(session=None), _finish_event(session=None))
        self._assert_rejected(text, "SESSION_MISSING")

    def test_multiple_sessions_rejected(self):
        self._assert_rejected(_jsonl(_text_event(), _finish_event(session="ses-2")),
                              "SESSION_MISMATCH")

    def test_expected_session_mismatch_rejected(self):
        self._assert_rejected(_jsonl(_text_event(), _finish_event()),
                              "SESSION_MISMATCH", expected_session="ses-other")

    def test_expected_model_without_model_rejected(self):
        text = _jsonl(_text_event(model=None), _finish_event(model=None))
        self._assert_rejected(text, "MODEL_MISMATCH", expected_model="other-model")

    def test_no_terminal_event_rejected(self):
        self._assert_rejected(_jsonl(_text_event()), "NO_TERMINAL_EVENT")

    def test_empty_stdout_rejected(self):
        self._assert_rejected("", "NO_TERMINAL_EVENT")

    def test_invalid_json_line_rejected(self):
        self._assert_rejected("{not json}\n", "INVALID_JSON")

    def test_non_string_text_rejected(self):
        text = _jsonl({"type": "text", "sessionID": "ses-1",
                       "part": {"type": "text", "text": 123}},
                      _finish_event())
        self._assert_rejected(text, "INVALID_EVENT")

    def test_no_text_events_rejected(self):
        self._assert_rejected(_jsonl(_finish_event()), "INVALID_EVENT")


class TestAcpCodec(unittest.TestCase):
    def test_request_framing_and_ids(self):
        codec = parsers.AcpCodec()
        first = json.loads(codec.request("initialize", {"protocolVersion": "1"}, 7))
        self.assertEqual(first, {"jsonrpc": "2.0", "id": 7,
                                 "method": "initialize",
                                 "params": {"protocolVersion": "1"}})
        second = json.loads(codec.request("ping"))
        self.assertEqual(second["id"], 8)

    def test_receive_parses_ndjson_chunks(self):
        codec = parsers.AcpCodec()
        first = codec.request("initialize")
        second = codec.request("ping", {"x": 1})
        messages = codec.receive(first + second)
        self.assertEqual([m["method"] for m in messages], ["initialize", "ping"])

    def test_receive_rejects_non_jsonrpc_frame(self):
        codec = parsers.AcpCodec()
        with self.assertRaises(parsers.StreamProtocolError) as ctx:
            codec.receive('{"jsonrpc":"1.0","id":1,"method":"x"}\n')
        self.assertEqual(ctx.exception.code, "INVALID_EVENT")

    def test_validate_initialize_accepts_synthetic_response(self):
        response = {"jsonrpc": "2.0", "id": 1,
                    "result": {"protocolVersion": "2025-06-18",
                               "serverInfo": {"name": "synthetic-workbuddy"},
                               "capabilities": {"tools": {}}}}
        verdict = parsers.validate_acp_initialize(response)
        self.assertTrue(verdict["ok"])
        self.assertIs(verdict["real"], False)
        self.assertTrue(verdict["synthetic"])
        self.assertEqual(verdict["server_name"], "synthetic-workbuddy")

    def test_validate_initialize_rejects_bad_shapes(self):
        cases = [
            ({"jsonrpc": "1.0", "result": {}}, "INVALID_EVENT"),
            ({"jsonrpc": "2.0", "error": {"code": -1}}, "CLIENT_ERROR_EVENT"),
            ({"jsonrpc": "2.0", "result": []}, "INVALID_EVENT"),
            ({"jsonrpc": "2.0", "result": {"serverInfo": {}}}, "INVALID_EVENT"),
            ("not-a-dict", "INVALID_EVENT"),
        ]
        for response, code in cases:
            with self.subTest(response=response):
                verdict = parsers.validate_acp_initialize(response)
                self.assertFalse(verdict["ok"])
                self.assertEqual(verdict["reason_code"], code)
                self.assertIs(verdict["real"], False)


if __name__ == "__main__":
    unittest.main()
