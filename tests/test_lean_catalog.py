import contextlib
import io
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock

from agenthub_orchestration.lean import Pool, run, TransportError
from agenthub_orchestration.lean_catalog import main, Catalog
from agenthub_orchestration.lean_transport import _decode


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root/"run-one"
        self.folder.mkdir()
        self.job = dict(goal="doc", tasks={"a":"write"}, preference="free_first", review=False)

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return main(list(args), self.root)

    def test_preferred(self):
        for role,model in (("simple","hy4flash-free"),("complex","deepseek-v4.1-flash"),
                           ("review","deepseek-v4.1-flash")):
            call = Mock(return_value='{"ok":true}')
            folder = self.root/role
            folder.mkdir()
            pool = Pool(folder, 8, call=call)
            pool.preference="free_first"
            pool.ask(role, {"goal":"hello"}, lambda x: x["ok"], 1)
            self.assertEqual(call.call_args.args[:2], ("intl",model))

    def test_disable_reset(self):
        self.cli("disable","intl-flash")
        call = Mock(return_value='{"content":"ok"}')
        run(self.folder,self.job,call=call)
        self.assertEqual(call.call_args.args[:2],("intl","deepseek-v4.1-flash"))
        self.cli("reset","intl-flash")
        self.assertEqual(Catalog(self.root/"workers.json").rows["intl-flash"],{})

    def test_restrict(self):
        call=Mock(side_effect=TransportError("429"))
        row=run(self.folder,dict(self.job,workers=["cn-flash"]),call=call)
        self.assertEqual(row["status"],"BLOCKED")
        call.assert_called_once()
        self.assertEqual(call.call_args.args[:2],("cn","hy4flash"))

    def test_failover(self):
        call=Mock(side_effect=[TransportError("429"),TransportError("429"),'{"content":"ok"}'])
        self.assertEqual(run(self.folder,self.job,call=call)["status"],"CANDIDATE")
        self.assertEqual([c.args[0] for c in call.call_args_list],["intl","intl","cn"])

    def test_refused(self):
        with self.assertRaisesRegex(TransportError,"refused"):
            _decode(b'{"choices":[{"finish_reason":"content_filter"}]}')
        call=Mock(return_value="I cannot assist with that request.")
        for _ in range(2):
            row=run(self.folder,self.job,call=call)
            self.assertEqual(row["failures"],["refused"])
        call.assert_called_once()

    def test_config(self):
        for url in ("http://example.org/chat/completions","https://user:pass@example.org/chat/completions",
                    "https://example.org/chat/completions?foo=x"):
            with self.assertRaises(SystemExit):
                self.cli("add","extra","--model","m","--url",url)
        self.cli("set","cn-flash","--priority","1","--roles","simple")
        call=Mock(return_value='{"content":"ok"}')
        run(self.folder,self.job,call=call)
        self.assertEqual(call.call_args.args[:2],("cn","hy4flash"))

    def test_local_extension(self):
        seen=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(dict(choices=[dict(message=dict(content="<<<FILE>>>\nhello\n<<<END>>>"))])).encode())
        server=self.enterContext(HTTPServer(("127.0.0.1",0),Handler))
        server.timeout=4
        thread=threading.Thread(target=server.handle_request,daemon=True)
        thread.start()
        self.cli("add","extra","--model","test1","--url",
                 f"http://127.0.0.1:{server.server_port}/v1/chat/completions","--priority","1")
        self.cli("set","extra","--model","test2")
        row=run(self.folder,self.job,limit=1)
        thread.join(timeout=5)
        self.assertEqual(row["status"],"CANDIDATE")
        self.assertEqual(seen,["test2"])
        self.cli("remove","extra")
        self.assertNotIn("extra",Catalog(self.root/"workers.json").rows)
