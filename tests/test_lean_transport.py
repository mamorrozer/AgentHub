import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_transport as api


class LeanTransportTests(unittest.TestCase):
    def chat(self, body, status=200, channel="cn"):
        with patch.object(api.http.client, "HTTPConnection") as http:
            conn = http.return_value
            response = conn.getresponse.return_value
            response.status = status
            response.read1.side_effect = [body.encode(), b""]
            result = api.send(channel, "hy4flash", "测试", 5)
            http.assert_called_once_with("127.0.0.1", 8790 if channel == "cn" else 8788, timeout=5)
            args = conn.request.call_args.args
            self.assertEqual(json.loads(args[2])["messages"][0]["content"], "测试")
            self.assertNotIn("Authorization", args[3])
            conn.close.assert_called_once()
            return result

    def test_text(self):
        self.assertEqual(self.chat('{"choices":[{"message":{"content":"OK"}}]}'), "OK")

    def test_sse(self):
        self.assertEqual(self.chat('data: {"choices":[{"delta":{"reasoning_content":"ignore"}}]}\n'
                                   'data: {"choices":[{"delta":{"content":"A"}}]}\n'
                                   'data: {"choices":[{"delta":{"content":"B"}}]}\ndata: [DONE]\n',
                                   channel="intl"), "AB")

    def test_reject_partial(self):
        for value in ('data: {"choices":[{"delta":{"content":"A"}}]}', '{}', 'not JSON',
                      '{"choices":[{"message":{"content":"A"},"finish_reason":"length"}]}'):
            with self.assertRaisesRegex(api.TransportError, "invalid"):
                self.chat(value)

    def test_http_error(self):
        for status, code in [(429, "429"), (401, "auth"), (503, "unavailable")]:
            with self.assertRaises(api.TransportError) as exc:
                self.chat("", status)
            self.assertEqual(exc.exception.code, code)
        with self.assertRaisesRegex(api.TransportError, "429"):
            self.chat('{"error":{"message":"rate limit"}}')

    @patch.object(api.shutil, "which", return_value="opencode.exe")
    @patch.object(api.subprocess, "run")
    def test_cli(self, run, which):
        def fake(argv, **kw):
            self.assertEqual(list(Path(kw["cwd"]).iterdir()), [])
            self.assertEqual(kw["input"], b"question")
            self.assertEqual(json.loads(kw["env"]["OPENCODE_CONFIG_CONTENT"])["permission"], {"*": "deny"})
            return SimpleNamespace(returncode=0, stdout=b'{"type":"text","part":{"text":"done"}}')
        run.side_effect = fake
        self.assertEqual(api.send("opencode", "opencode/mimo-v2.6-flash-free", "question", 3), "done")
        run.side_effect = api.subprocess.TimeoutExpired("cmd", 3)
        with self.assertRaisesRegex(api.TransportError, "timeout"):
            api.send("opencode", "opencode/mimo-v2.6-flash-free", "question", 3)
        with self.assertRaisesRegex(api.TransportError, "invalid"):
            api.send("opencode", "opencode/paid", "question", 3)
        self.assertEqual(run.call_count, 2)
        run.side_effect = None
        run.return_value = SimpleNamespace(returncode=1, stdout=b"Unexpected server error",
                                          stderr=b"ProviderModelNotFoundError: Model not found")
        with self.assertRaisesRegex(api.TransportError, "model_not_found"):
            api.send("opencode", "opencode/hy4-flash-free", "question", 3)
        self.assertIn("--print-logs", run.call_args.args[0])

    def test_quota_in_success_response(self):
        with self.assertRaisesRegex(api.TransportError, "429"):
            self.chat(json.dumps({"choices":[{"message":{"content":"免费额度已用完"}}]}))
