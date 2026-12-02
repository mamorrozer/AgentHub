import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

from workbuddy_openapi import WorkBuddyOpenApiAdapter


class FakeWorkBuddyHandler(BaseHTTPRequestHandler):
    requests = []
    mode = "ok"
    barrier = None

    def log_message(self, *_args):
        return

    def _json(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # The timeout test intentionally closes the client socket first.
            pass

    def do_GET(self):
        parsed = urlsplit(self.path)
        self.__class__.requests.append(("GET", parsed.path, parse_qs(parsed.query), self.headers.get("Authorization")))
        if self.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "https://example.invalid/collect")
            self.end_headers()
            return
        if self.mode == "http_error":
            return self._json(403, {"code": 40301, "msg": "scope denied", "request_id": "req-fake", "data": {}})
        if parsed.path.endswith("/localassistant"):
            return self._json(200, {"code": 0, "msg": "success", "request_id": "req-fake", "data": {"online": True}})
        if parsed.path.endswith("/localassistant/message"):
            return self._json(200, {"code": 0, "msg": "success", "request_id": "req-fake", "data": {"messages": [{"message_id": "msg-synthetic-1", "role": "assistant", "content": ["synthetic reply"], "msg_type": "text", "created_at": "2026-11-29T00:00:00Z", "attachments": [], "metadata": {}}]}})
        return self._json(404, {"code": 404, "msg": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.__class__.requests.append(("POST", self.path, body, self.headers.get("Authorization")))
        if self.mode == "app_error":
            return self._json(200, {"code": 10007, "msg": "permission denied", "request_id": "req-fake", "data": {}})
        if self.mode == "malformed_app_error":
            return self._json(200, {"code": 10007, "msg": "permission denied", "data": {}})
        if self.mode == "http_forbidden":
            return self._json(403, {"code": 40301, "msg": "forbidden", "request_id": "req-fake", "data": {}})
        if self.mode == "http_whitespace_request_id":
            return self._json(403, {"code": 40301, "msg": "forbidden", "request_id": "  \t ", "data": {}})
        if self.mode == "http_server_error":
            return self._json(503, {"code": 50301, "msg": "unavailable", "request_id": "req-fake", "data": {}})
        if self.mode == "http_ambiguous":
            self.send_error(502, "upstream failure")
            return
        if self.mode in ("redirect_302_body", "redirect_307_body"):
            self._json_redirect(302 if self.mode == "redirect_302_body" else 307)
            return
        if self.mode == "invalid_json":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(b"{")
            return
        if self.mode == "partial_response":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "200")
            self.end_headers()
            self.wfile.write(b'{"code":0,"data":')
            self.wfile.flush()
            self.close_connection = True
            return
        if self.mode == "block":
            self.__class__.barrier.wait(timeout=3)
        if self.mode == "blank_message_id":
            return self._json(200, {"code": 0, "msg": "success", "request_id": "req-fake",
                                    "data": {"message_id": "   "}})
        return self._json(200, {"code": 0, "msg": "success", "request_id": "req-fake", "data": {"message_id": "msg-synthetic-1"}})

    def _json_redirect(self, status):
        body = json.dumps({"code": status * 100 + 1, "msg": "redirect rejected",
                           "request_id": "req-fake", "data": {}}).encode("utf-8")
        self.send_response(status)
        self.send_header("Location", "/openapi/v2/localassistant/message")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class WorkBuddyOpenApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeWorkBuddyHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%s/openapi/v2" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        FakeWorkBuddyHandler.requests = []
        FakeWorkBuddyHandler.mode = "ok"
        FakeWorkBuddyHandler.barrier = None
        self.adapter = WorkBuddyOpenApiAdapter(
            base_url=self.base_url,
            bearer_provider=lambda: "synthetic.test-only-value",
        )

    def test_health_check_uses_localassistant_endpoint_and_normalizes(self):
        result = self.adapter.health_check()
        self.assertEqual(result["status"], "READY")
        self.assertTrue(result["data"]["online"])
        method, path, _query, auth = FakeWorkBuddyHandler.requests[-1]
        self.assertEqual((method, path), ("GET", "/openapi/v2/localassistant"))
        self.assertTrue(auth.startswith("Bearer "))

    def test_dispatch_posts_text_and_returns_message_id_without_fake_session(self):
        result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-synthetic-1"})
        self.assertEqual(result["status"], "SUBMITTED")
        self.assertEqual(result["run_id"], "run-synthetic-1")
        self.assertIsNone(result["session_id"])
        method, path, body, _auth = FakeWorkBuddyHandler.requests[-1]
        self.assertEqual(method, "POST")
        self.assertEqual(path, "/openapi/v2/localassistant/message")
        self.assertEqual(body, {"content": "synthetic request", "msg_type": "text"})
        self.assertEqual(result["message_id"], "msg-synthetic-1")

    def test_poll_uses_incremental_message_id(self):
        self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-synthetic-1"})
        result = self.adapter.poll("run-synthetic-1")
        self.assertEqual(result["status"], "READY")
        method, path, query, _auth = FakeWorkBuddyHandler.requests[-1]
        self.assertEqual((method, path), ("GET", "/openapi/v2/localassistant/message"))
        self.assertEqual(query, {"message_id": ["msg-synthetic-1"]})
        self.assertEqual(result["completion_status"], "NOT_VERIFIED")

    def test_http_and_application_errors_are_not_reported_as_success(self):
        FakeWorkBuddyHandler.mode = "http_error"
        http_result = self.adapter.health_check()
        self.assertEqual(http_result["status"], "BLOCKED")
        self.assertEqual(http_result["error_code"], "HTTP_403")
        FakeWorkBuddyHandler.mode = "app_error"
        app_result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-synthetic-2"})
        self.assertEqual(app_result["status"], "BLOCKED")
        self.assertEqual(app_result["error_code"], "WORKBUDDY_API_10007")

    def test_ambiguous_http_post_errors_are_uncertain_without_automatic_retry(self):
        for mode in ("http_server_error", "http_ambiguous"):
            with self.subTest(mode=mode):
                FakeWorkBuddyHandler.mode = mode
                FakeWorkBuddyHandler.requests = []
                result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": f"run-{mode}"})
                self.assertEqual(result["status"], "UNCERTAIN")
                self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")
                self.assertEqual(len([r for r in FakeWorkBuddyHandler.requests if r[0] == "POST"]), 1)

    def test_http_response_with_explicit_application_rejection_is_blocked(self):
        FakeWorkBuddyHandler.mode = "http_forbidden"
        result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-rejected"})
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["error_code"], "WORKBUDDY_API_40301")
        self.assertEqual(len([r for r in FakeWorkBuddyHandler.requests if r[0] == "POST"]), 1)

    def test_whitespace_request_id_does_not_prove_http_post_rejection(self):
        FakeWorkBuddyHandler.mode = "http_whitespace_request_id"
        result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-bad-request-id"})
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")

    def test_repeated_run_id_cannot_reuse_stale_message_mapping(self):
        task = {"prompt": "synthetic request", "run_id": "run-reused"}
        first = self.adapter.dispatch(task)
        self.assertEqual(first["status"], "SUBMITTED")
        self.assertEqual(first["message_id"], "msg-synthetic-1")

        repeated = self.adapter.dispatch(task)
        self.assertEqual(repeated["status"], "UNCERTAIN")
        self.assertEqual(repeated["error_code"], "DUPLICATE_RUN_ID")
        polled = self.adapter.poll("run-reused")
        self.assertEqual(polled["status"], "NOT_VERIFIED")
        self.assertEqual([request[0] for request in FakeWorkBuddyHandler.requests], ["POST"])

    def test_concurrent_duplicate_run_id_sends_exactly_one_post(self):
        class RaceWindowSet(set):
            def __init__(self):
                super().__init__()
                self.checked = threading.Barrier(2)

            def __contains__(self, value):
                already_attempted = super().__contains__(value)
                try:
                    self.checked.wait(timeout=0.1)
                except threading.BrokenBarrierError:
                    pass
                return already_attempted

        self.adapter._dispatch_attempted = RaceWindowSet()
        results = []
        task = {"prompt": "synthetic request", "run_id": "run-concurrent-duplicate"}
        workers = [threading.Thread(target=lambda: results.append(self.adapter.dispatch(task)))
                   for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=2)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(results), 2)
        posts = [request for request in FakeWorkBuddyHandler.requests if request[0] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(sorted(result["status"] for result in results), ["SUBMITTED", "UNCERTAIN"])

    def test_duplicate_dispatch_waits_for_an_inflight_poll_of_old_message(self):
        self.adapter._dispatch_attempted.add("run-poll-race")
        self.adapter._run_to_message["run-poll-race"] = "old-message"
        get_started = threading.Event()
        release_get = threading.Event()
        duplicate_returned = threading.Event()

        def blocked_get(method, path, *, query=None, body=None):
            self.assertEqual(method, "GET")
            self.assertEqual(query, {"message_id": "old-message"})
            get_started.set()
            release_get.wait(timeout=2)
            return {"messages": []}, None

        self.adapter._request = blocked_get
        poll_results = []
        dispatch_results = []
        poll_worker = threading.Thread(target=lambda: poll_results.append(
            self.adapter.poll("run-poll-race")))

        def repeat_dispatch():
            dispatch_results.append(self.adapter.dispatch({
                "prompt": "synthetic", "run_id": "run-poll-race"}))
            duplicate_returned.set()

        poll_worker.start()
        self.assertTrue(get_started.wait(timeout=1))
        dispatch_worker = threading.Thread(target=repeat_dispatch)
        dispatch_worker.start()
        self.assertFalse(duplicate_returned.wait(timeout=0.05))
        release_get.set()
        poll_worker.join(timeout=2)
        dispatch_worker.join(timeout=2)

        self.assertTrue(duplicate_returned.is_set())
        self.assertEqual(poll_results[0]["status"], "READY")
        self.assertEqual(dispatch_results[0]["status"], "UNCERTAIN")
        self.assertEqual(dispatch_results[0]["error_code"], "DUPLICATE_RUN_ID")

    def test_redirect_http_errors_are_uncertain_and_never_followed(self):
        for mode in ("redirect_302_body", "redirect_307_body"):
            with self.subTest(mode=mode):
                FakeWorkBuddyHandler.mode = mode
                FakeWorkBuddyHandler.requests = []
                result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": f"run-{mode}"})
                self.assertEqual(result["status"], "UNCERTAIN")
                self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")
                self.assertEqual(len(FakeWorkBuddyHandler.requests), 1)
                self.assertEqual(FakeWorkBuddyHandler.requests[0][0], "POST")

    def test_blank_message_id_is_uncertain_and_cannot_be_polled(self):
        FakeWorkBuddyHandler.mode = "blank_message_id"
        dispatched = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-blank-id"})
        self.assertEqual(dispatched["status"], "UNCERTAIN")
        self.assertEqual(dispatched["error_code"], "MISSING_MESSAGE_ID")
        polled = self.adapter.poll("run-blank-id")
        self.assertEqual(polled["status"], "NOT_VERIFIED")
        self.assertEqual(len(FakeWorkBuddyHandler.requests), 1)
        self.assertEqual(FakeWorkBuddyHandler.requests[0][0], "POST")

    def test_incomplete_error_envelope_does_not_prove_post_rejection(self):
        FakeWorkBuddyHandler.mode = "malformed_app_error"
        result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-ambiguous-app-error"})
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")

    def test_invalid_and_partial_post_responses_are_uncertain_without_retry(self):
        for mode in ("invalid_json", "partial_response"):
            with self.subTest(mode=mode):
                FakeWorkBuddyHandler.mode = mode
                FakeWorkBuddyHandler.requests = []
                result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": f"run-{mode}"})
                self.assertEqual(result["status"], "UNCERTAIN")
                self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")
                self.assertEqual(len([r for r in FakeWorkBuddyHandler.requests if r[0] == "POST"]), 1)

    def test_post_response_read_exception_is_uncertain_and_redacted(self):
        from unittest import mock

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                raise RuntimeError("Bearer synthetic-token-leak-value")

        class Opener:
            def open(self, _request, timeout):
                return Response()

        with mock.patch("workbuddy_openapi.urllib.request.build_opener", return_value=Opener()):
            result = self.adapter.dispatch({"prompt": "synthetic request", "run_id": "run-read-error"})
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")
        self.assertNotIn("synthetic-token-leak-value", json.dumps(result))

    def test_bearer_provider_exception_is_fixed_and_does_not_leak_or_request(self):
        def broken_provider():
            raise RuntimeError("Bearer synthetic-token-leak-value")

        adapter = WorkBuddyOpenApiAdapter(base_url=self.base_url, bearer_provider=broken_provider)
        result = adapter.health_check()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["error_code"], "AUTH_REQUIRED")
        self.assertEqual(result["error_summary"], "Authorized credentials are unavailable.")
        self.assertNotIn("synthetic-token-leak-value", json.dumps(result))
        self.assertEqual(FakeWorkBuddyHandler.requests, [])

    def test_arbitrary_https_host_is_rejected_before_any_credential_access(self):
        provider_calls = []
        official = WorkBuddyOpenApiAdapter()
        self.assertEqual(official.base_url, "https://www.workbuddy.cn/openapi/v2")
        with self.assertRaises(ValueError):
            WorkBuddyOpenApiAdapter(
                base_url="https://attacker.invalid/openapi/v2",
                bearer_provider=lambda: provider_calls.append(True) or "synthetic-token",
            )
        self.assertEqual(provider_calls, [])

    def test_redirect_is_not_followed_with_authorization_header(self):
        FakeWorkBuddyHandler.mode = "redirect"
        result = self.adapter.health_check()
        self.assertEqual(result["status"], "BLOCKED")
        self.assertEqual(result["error_code"], "HTTP_302")
        self.assertEqual(len(FakeWorkBuddyHandler.requests), 1)

    def test_cancel_is_explicitly_unsupported_by_documented_localassistant_api(self):
        result = self.adapter.cancel("run-synthetic-1")
        self.assertEqual(result["status"], "UNSUPPORTED")
        self.assertEqual(result["error_code"], "CAPABILITY_UNSUPPORTED")
        self.assertEqual(FakeWorkBuddyHandler.requests, [])

    def test_timed_out_post_is_uncertain_and_not_automatically_retried(self):
        FakeWorkBuddyHandler.mode = "block"
        FakeWorkBuddyHandler.barrier = threading.Event()
        adapter = WorkBuddyOpenApiAdapter(
            base_url=self.base_url,
            bearer_provider=lambda: "synthetic.test-only-value",
            timeout=0.05,
        )
        result = adapter.dispatch({"prompt": "synthetic request", "run_id": "run-synthetic-timeout"})
        self.assertEqual(result["status"], "UNCERTAIN")
        self.assertEqual(result["error_code"], "REQUEST_OUTCOME_UNCERTAIN")
        posts = [entry for entry in FakeWorkBuddyHandler.requests if entry[0] == "POST"]
        self.assertEqual(len(posts), 1)
        FakeWorkBuddyHandler.barrier.set()

    def test_no_auth_value_is_in_returned_result(self):
        result = self.adapter.health_check()
        serialized = json.dumps(result)
        self.assertNotIn("synthetic.test-only-value", serialized)
        self.assertNotIn("Authorization", serialized)


if __name__ == "__main__":
    unittest.main()


