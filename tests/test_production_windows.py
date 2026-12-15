"""Windows measurements and disposable synthetic primitive tests."""
import ctypes
import importlib
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


@unittest.skipUnless(os.name == "nt", "real Windows APIs required")
class WindowsMeasurementTests(unittest.TestCase):
    def api(self):
        try:
            return importlib.import_module("agenthub_host.windows")
        except ModuleNotFoundError:
            self.fail("production Windows measurement module is missing")

    def test_current_identity_matches_os_whoami_sid(self):
        api = self.api()
        measured = api.measure_current_process()
        whoami = subprocess.run(["whoami.exe", "/user", "/fo", "csv", "/nh"],
                                check=True, capture_output=True, text=True).stdout
        self.assertIn(measured["sid"], whoami)
        self.assertEqual(measured["pid"], os.getpid())
        self.assertGreater(measured["creation_ticks"], 0)
        self.assertEqual(measured["measurement_source"], "WINDOWS_PROCESS_TOKEN")
        self.assertIsInstance(measured["appcontainer"], bool)
        self.assertIsInstance(measured["capabilities"], list)
        self.assertIsInstance(measured["privileges"], list)
        self.assertIsInstance(measured["groups"], list)
        if not measured["appcontainer"]:
            self.assertIsNone(measured["appcontainer_sid"])

    def test_native_loader_ignores_shadowed_client_integration_namespace(self):
        api = self.api()
        previous = api._native()
        shadow = ModuleType("client_integration")
        shadow.__path__ = []
        with patch.dict(sys.modules), patch.object(api, "_NATIVE_MODULE", None, create=True):
            for name in list(sys.modules):
                if name.startswith("client_integration.vendor") or name == previous.__name__:
                    del sys.modules[name]
            sys.modules["client_integration"] = shadow
            loaded = api._native()
            self.assertTrue(os.path.samefile(loaded.__file__, os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(api.__file__))), "adapters", "client_integration",
                "vendor", "task27_src", "launch_broker", "backends", "winapi.py")))
            self.assertIs(sys.modules["client_integration"], shadow)
            self.assertIs(api._native(), loaded)
            self.assertEqual(api.measure_current_process()["pid"], os.getpid())

    def test_process_creation_identity_rejects_pid_reuse(self):
        api = self.api()
        measured = api.measure_process(os.getpid())
        self.assertEqual(measured["sid"], api.measure_current_process()["sid"])
        with self.assertRaises(api.WindowsHostBlocked) as caught:
            api.measure_process(os.getpid(), expected_creation_filetime=measured["creation_ticks"] + 1)
        self.assertEqual(caught.exception.code, "PROCESS_CREATION_TIME_MISMATCH")

    def test_invalid_pid_and_token_fail_without_default_identity(self):
        api = self.api()
        with self.assertRaises(ValueError):
            api.measure_process(0)
        with self.assertRaises(OSError):
            api.measure_token(0)

    def test_missing_service_is_explicit_not_running_claim(self):
        api = self.api()
        with self.assertRaises(OSError) as caught:
            api.measure_service("AgentHubSyntheticDefinitelyMissingService")
        self.assertEqual(caught.exception.winerror, 1060)

    def test_existing_service_readonly_config_is_not_current_host(self):
        api = self.api()
        service = api.measure_service("EventLog")
        self.assertTrue(service["binary_path"])
        self.assertTrue(service["service_account"])
        self.assertFalse(service["matches_current_process"])
        self.assertEqual(service["measurement_source"], "WINDOWS_SCM_READ_ONLY")
        self.assertIn("recovery_actions", service)

    def test_launcher_cannot_be_enabled_by_claimed_configuration(self):
        api = self.api()
        backend = api.WindowsIsolationBackend()
        preflight = backend.preflight(profile_name="synthetic-profile")
        self.assertEqual(preflight["status"], "BLOCKED")
        self.assertIn("DEDICATED_TOKEN_REQUIRED", preflight["blockers"])
        self.assertFalse(preflight["launch_supported"])
        with self.assertRaises(api.WindowsHostBlocked) as caught:
            backend.launch([sys.executable, "-c", "raise RuntimeError('must not execute')"],
                           profile_name="synthetic-profile", token_handle=123)
        self.assertEqual(caught.exception.code, "TWO_PHASE_LAUNCH_REQUIRED")

    def test_native_prepare_requires_supplied_dedicated_token(self):
        api = self.api()
        with self.assertRaises(api.WindowsHostBlocked) as caught:
            api.WindowsIsolationBackend().prepare_suspended(
                [sys.executable, "-c", "raise RuntimeError('must not execute')"],
                cwd=os.getcwd(), env={}, profile_name="synthetic-profile",
                expected_executor_sid="S-1-5-21-1-2-3-1001",
                expected_executable_sha256="0" * 64, launch_id="test-no-token")
        self.assertEqual(caught.exception.code, "DEDICATED_TOKEN_REQUIRED")

    def test_real_startup_attributes_use_zero_capabilities_and_atomic_job(self):
        api = self.api()
        native = api._native()
        sid = api.derive_appcontainer_sid("AgentHub.Synthetic.NotProvisioned")
        self.assertTrue(sid.startswith("S-1-15-2-"))
        self.assertEqual(sid, api.derive_appcontainer_sid("AgentHub.Synthetic.NotProvisioned"))
        job, _ = native.create_job(kill_on_close=True)
        try:
            with api._StartupAttributes(sid, job) as attributes:
                self.assertEqual(attributes.security.CapabilityCount, 0)
                self.assertFalse(attributes.security.Capabilities)
                self.assertEqual(list(attributes.jobs), [job])
                self.assertTrue(attributes.pointer)
                self.assertEqual(ctypes.sizeof(attributes.security), 2 * ctypes.sizeof(ctypes.c_void_p) + 8)
        finally:
            native.kernel32.CloseHandle(job)

    def test_prepare_rejects_current_user_token_even_with_pinned_sid(self):
        api = self.api()
        native = api._native()
        token = native.HANDLE()
        self.assertTrue(native.kernel32.OpenProcessToken(native.kernel32.GetCurrentProcess(),
                        native.TOKEN_QUERY, ctypes.byref(token)))
        try:
            with self.assertRaises(api.WindowsHostBlocked) as caught:
                api.WindowsIsolationBackend().prepare_suspended([sys.executable],
                    cwd=os.getcwd(), env={}, profile_name="synthetic-profile",
                    token_handle=token, expected_executor_sid=api.measure_current_process()["sid"],
                    expected_executable_sha256="0" * 64, launch_id="test-same-user")
            self.assertEqual(caught.exception.code, "EXECUTOR_SID_NOT_DISTINCT")
        finally:
            native.kernel32.CloseHandle(token)

    def test_two_phase_control_cannot_resume_without_durable_signed_permit(self):
        api = self.api()
        native = api._native()
        job, flags = native.create_job(kill_on_close=True)
        startup = native.STARTUPINFOW()
        startup.cb = ctypes.sizeof(startup)
        info = native.PROCESS_INFORMATION()
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(
            [sys.executable, "-I", "-c", "import time;time.sleep(30)"]))
        control = None
        try:
            self.assertTrue(native.kernel32.CreateProcessW(sys.executable, command,
                None, None, False, native.CREATE_SUSPENDED | native.CREATE_NO_WINDOW,
                None, None, ctypes.byref(startup), ctypes.byref(info)))
            native.assign_process_to_job(job, info.hProcess)
            observation = api.measure_process(info.dwProcessId)
            control = api._SuspendedControl(info, job, observation, launch_id="synthetic-control")
            self.assertEqual(control.poll()["state"], "SUSPENDED")
            with self.assertRaises(api.WindowsHostBlocked) as caught:
                control.resume()
            self.assertEqual(caught.exception.code, "HOST_INSTANCE_REQUIRED")
            with self.assertRaises(api.WindowsHostBlocked) as internal_only:
                control.resume_canary_probe()
            self.assertEqual(internal_only.exception.code, "CANARY_PROBE_RESUME_INTERNAL_ONLY")
            self.assertEqual(control.poll()["state"], "SUSPENDED")
            from agenthub_host.keys import CngKeyProvider, KeyPurpose, TrustCatalogue
            from agenthub_host.state import ReplayJournal
            key = CngKeyProvider.provision("disposable-test-" + uuid.uuid4().hex, KeyPurpose.HOST)
            try:
                catalogue = TrustCatalogue([key.trust_record(not_before=100, not_after=500)])
                with tempfile.TemporaryDirectory() as directory:
                    journal = ReplayJournal(os.path.join(directory, "resume.sqlite"))
                    journal.consume("synthetic-grant", "synthetic-nonce", "a" * 64,
                                    "synthetic-control", "synthetic-host-instance")
                    payload = {"schema": "agenthub.production-resume-permit/1",
                        "launch_id": "synthetic-control", "grant_id": "synthetic-grant",
                        "request_sha256": "a" * 64, "policy_sha256": "invalid",
                        "security_policy_sha256": "c" * 64,
                        "scope_sha256": "d" * 64,
                        "qualification_id": "synthetic-q",
                        "canary_proof_sha256": "e" * 64,
                        "host_instance": "synthetic-host-instance",
                        "observation": control.observation}
                    permit = key.sign_envelope(payload, operation="resume-permit", issued_at=200, expires_at=300)
                    with self.assertRaises(api.WindowsHostBlocked) as invalid:
                        control.resume(fact_envelope=permit, catalogue=catalogue, journal=journal,
                                       host_instance="synthetic-host-instance", now=250)
                    self.assertEqual(invalid.exception.code, "RESUME_PERMIT_BINDING_MISMATCH")
                    payload["policy_sha256"] = "b" * 64
                    permit = key.sign_envelope(payload, operation="resume-permit", issued_at=200, expires_at=300)
                    with self.assertRaises(api.WindowsHostBlocked) as not_durable:
                        control.resume(fact_envelope=permit, catalogue=catalogue, journal=journal,
                                       host_instance="synthetic-host-instance", now=250)
                    self.assertEqual(not_durable.exception.code, "RESUME_PERMIT_NOT_DURABLE")
                    journal.transition("synthetic-control", "PREPARING", expected_state="CONSUMED")
                    journal.transition("synthetic-control", "PREPARED", expected_state="PREPARING",
                                       fact_name="resume_permit", fact_envelope=permit)
                    journal.transition("synthetic-control", "STARTING", expected_state="PREPARED")
                    with self.assertRaises(api.WindowsHostBlocked) as unqualified:
                        control.resume(fact_envelope=permit, catalogue=catalogue, journal=journal,
                                       host_instance="synthetic-host-instance", now=250)
                    self.assertEqual(unqualified.exception.code, "ISOLATION_CANARIES_NOT_QUALIFIED")
                    self.assertEqual(control.poll()["state"], "SUSPENDED")
            finally:
                key.delete_disposable_for_test()
            original = control.observation
            original["sid"] = "forged"
            self.assertNotEqual(control.observation["sid"], "forged")
            result = control.cancel()
            self.assertEqual(result["active_processes"], 0)
            self.assertEqual(result["state"], "CANCELLED")
            control.close()
            control.close()
        finally:
            if control is not None:
                control.close()
            else:
                native.terminate_job(job)
                if info.hProcess:
                    native.kernel32.TerminateProcess(info.hProcess, 1)
                for handle in (info.hThread, info.hProcess, job):
                    if handle:
                        native.kernel32.CloseHandle(handle)

    def test_close_attempts_all_handles_and_retries_only_failed_native_close(self):
        api = self.api()
        attempted = []
        def close_handle(handle):
            attempted.append(handle)
            return handle != 33 or attempted.count(33) > 1
        native = SimpleNamespace(kernel32=SimpleNamespace(CloseHandle=close_handle),
            terminate_job=lambda *args: None, wait_process=lambda *args: True,
            job_active_processes=lambda *args: 0, get_exit_code=lambda *args: 1)
        info = SimpleNamespace(hProcess=33, hThread=32, dwProcessId=9)
        with patch.object(api, "_native", return_value=native):
            control = api._SuspendedControl(info, 31, {"pid": 9}, launch_id="fake-cleanup", pinned=34)
        with self.assertRaises(api.WindowsHostBlocked) as caught:
            control.close()
        self.assertEqual(caught.exception.code, "HANDLE_CLEANUP_FAILED")
        self.assertEqual(attempted, [31, 32, 33, 34])
        self.assertFalse(control._closed)
        self.assertEqual(control._process, 33)
        self.assertIsNone(control._job)
        self.assertIsNone(control._thread)
        self.assertIsNone(control._pinned)
        control.close()
        self.assertTrue(control._closed)
        self.assertEqual(attempted, [31, 32, 33, 34, 33])

    def test_resume_identity_drift_cleans_the_job_before_reporting_failure(self):
        api = self.api()
        native = SimpleNamespace(kernel32=SimpleNamespace(
            ResumeThread=lambda _thread: 1,
            IsProcessInJob=lambda *_args: 1,
        ))
        expected = {"pid": 41, "creation_ticks": "100", "sid": "S-1-5-21-1",
                    "image_path": r"C:\\probe.exe", "appcontainer": True,
                    "appcontainer_sid": "S-1-15-2-1", "capabilities": [],
                    "elevated": False, "integrity_rid": 0x1000,
                    "host_sid": "S-1-5-21-2", "profile_name": "test",
                    "job_assigned": True, "job_kill_on_close": True}
        measured = dict(expected, sid="S-1-5-21-9")
        with patch.object(api, "_native", return_value=native), \
             patch.object(api, "_measure_process_handle", return_value=measured):
            control = api._SuspendedControl(
                SimpleNamespace(hProcess=10, hThread=11, dwProcessId=41),
                12, expected, launch_id="synthetic-resume-drift")
            cleanup_reasons = []
            control.cancel = lambda reason: (cleanup_reasons.append(reason) or {
                "process_exited": True, "tree_empty": True})
            with self.assertRaises(api.WindowsHostBlocked) as caught:
                control._do_resume()
            self.assertEqual(caught.exception.code, "SUSPENDED_CHILD_ISOLATION_MISMATCH")
            self.assertEqual(cleanup_reasons, ["POST_RESUME_IDENTITY_FAILURE"])

    def test_resume_accepts_native_bool_integer_and_requires_single_suspend_count(self):
        api = self.api()
        expected = {
            "pid": 41, "creation_ticks": "100", "sid": "S-1-5-21-1",
            "image_path": r"C:\probe.exe", "appcontainer": True,
            "appcontainer_sid": "S-1-15-2-1", "capabilities": [],
            "elevated": False, "integrity_rid": 0x1000,
            "host_sid": "S-1-5-21-2", "profile_name": "test",
            "job_assigned": True, "job_kill_on_close": True,
        }
        measured = dict(expected)

        def is_in_job(_process, _job, pointer):
            ctypes.cast(pointer, ctypes.POINTER(ctypes.c_long)).contents.value = 1
            return 1

        native = SimpleNamespace(kernel32=SimpleNamespace(
            ResumeThread=lambda _thread: 1,
            IsProcessInJob=is_in_job,
        ))
        with patch.object(api, "_native", return_value=native), \
             patch.object(api, "_measure_process_handle", return_value=measured):
            control = api._SuspendedControl(
                SimpleNamespace(hProcess=10, hThread=11, dwProcessId=41),
                12, expected, launch_id="resume-native-bool")
            control.cancel = lambda _reason: self.fail("successful resume must not cancel")
            observation = control._do_resume()
        self.assertEqual(control._state, "RUNNING")
        self.assertTrue(observation["started"])

        for previous_count, expected_code in (
            (0, "RESUME_THREAD_SUSPEND_COUNT_MISMATCH"),
            (2, "RESUME_THREAD_SUSPEND_COUNT_MISMATCH"),
            (0xFFFFFFFF, "RESUME_THREAD_FAILED"),
        ):
            with self.subTest(previous_count=previous_count):
                native = SimpleNamespace(kernel32=SimpleNamespace(
                    ResumeThread=lambda _thread, value=previous_count: value,
                ))
                with patch.object(api, "_native", return_value=native):
                    control = api._SuspendedControl(
                        SimpleNamespace(hProcess=10, hThread=11, dwProcessId=41),
                        12, expected, launch_id="resume-count-" + str(previous_count))
                cancelled = []
                control.cancel = lambda reason: (
                    cancelled.append(reason) or
                    {"process_exited": True, "tree_empty": True}
                )
                with self.assertRaises(api.WindowsHostBlocked) as caught:
                    control._do_resume()
                self.assertEqual(caught.exception.code, expected_code)
                self.assertEqual(cancelled, ["POST_RESUME_IDENTITY_FAILURE"])
                self.assertEqual(control._state, "SUSPENDED")
    def test_job_cleanup_timeout_never_reports_tree_empty(self):
        api = self.api()
        native = SimpleNamespace(
            terminate_job=lambda *_args: None,
            wait_process=lambda *_args: True,
            job_active_processes=lambda _job: 1,
        )
        with patch.object(api, "_native", return_value=native):
            control = api._SuspendedControl(
                SimpleNamespace(hProcess=10, hThread=11, dwProcessId=41),
                12, {"pid": 41}, launch_id="synthetic-job-timeout")
            with patch.object(api.time, "monotonic", side_effect=[0.0, 4.0]), \
                 patch.object(api.time, "sleep"):
                with self.assertRaises(api.WindowsHostBlocked) as caught:
                    control.cancel("TIMEOUT")
        self.assertEqual(caught.exception.code, "JOB_CLEANUP_NOT_CONFIRMED")

    def test_same_user_token_and_network_capabilities_are_blocked(self):
        api = self.api()
        native = api._native()
        token = native.HANDLE()
        self.assertTrue(native.kernel32.OpenProcessToken(native.kernel32.GetCurrentProcess(),
                        native.TOKEN_QUERY, ctypes.byref(token)))
        try:
            result = api.WindowsIsolationBackend().preflight(
                profile_name="synthetic-profile", token_handle=token,
                capabilities=["internetClient"])
            self.assertIn("EXECUTOR_SID_NOT_DISTINCT", result["blockers"])
            self.assertIn("CAPABILITIES_NOT_SUPPORTED", result["blockers"])
            self.assertEqual(result["executor"]["sid"], result["host"]["sid"])
        finally:
            native.kernel32.CloseHandle(token)

    def test_job_configuration_reports_lifecycle_only(self):
        result = self.api().probe_job_lifecycle()
        self.assertEqual(result["status"], "MEASURED")
        self.assertTrue(result["limit_flags"] & 0x2000)
        self.assertFalse(result["limit_flags"] & (0x800 | 0x1000))
        self.assertEqual(result["filesystem_boundary"], "NOT_VERIFIED")
        self.assertEqual(result["network_boundary"], "NOT_VERIFIED")
        self.assertFalse(result["is_sandbox"])

    def test_real_job_close_kills_disposable_synthetic_process_tree(self):
        native = self.api()._native()
        job, _ = native.create_job(kill_on_close=True, active_limit=4)
        startup = native.STARTUPINFOW()
        startup.cb = ctypes.sizeof(startup)
        info = native.PROCESS_INFORMATION()
        child_handle = None
        executable = getattr(sys, "_base_executable", sys.executable)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        marker = os.path.join(temporary.name, "synthetic-child-ready.pid")
        # The base executable avoids the Windows venv redirector. Detached
        # processes also avoid the hidden conhost processes observed with
        # CREATE_NO_WINDOW in the installed fixture. Publish the child PID only after Popen has
        # completed, rather than guessing readiness from an intermediate count.
        script = ("import subprocess,time,pathlib,os;"
                  f"child=subprocess.Popen([{executable!r},'-I','-c','import time;time.sleep(30)'],creationflags=subprocess.DETACHED_PROCESS);"
                  f"marker=pathlib.Path({marker!r});"
                  "temporary=marker.with_suffix('.tmp');"
                  "temporary.write_text(str(child.pid),encoding='ascii');"
                  "os.replace(temporary,marker);time.sleep(30)")
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline([executable, "-I", "-c", script]))
        try:
            self.assertTrue(native.kernel32.CreateProcessW(
                executable, command, None, None, False,
                native.CREATE_SUSPENDED | subprocess.DETACHED_PROCESS,
                None, None, ctypes.byref(startup), ctypes.byref(info)))
            native.assign_process_to_job(job, info.hProcess)
            self.assertEqual(native.job_active_processes(job), 1)
            child_identity = self.api().measure_process(info.dwProcessId)
            self.assertEqual(child_identity["sid"], self.api().measure_current_process()["sid"])
            self.assertEqual(os.path.normcase(child_identity["image_path"]), os.path.normcase(executable))
            self.assertNotEqual(native.kernel32.ResumeThread(info.hThread), 0xFFFFFFFF)
            deadline = time.monotonic() + 8
            while not os.path.isfile(marker) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(os.path.isfile(marker), "synthetic root did not report child readiness")
            with open(marker, encoding="ascii") as source:
                child_pid = int(source.read())
            descendants = native.live_descendants(info.dwProcessId)
            self.assertEqual(native.job_active_processes(job), 2,
                repr([(pid, self.api().measure_process(pid)["image_path"]) for pid in descendants]))
            self.assertEqual(descendants, [child_pid])
            reported_child = self.api().measure_process(child_pid)
            self.assertEqual(os.path.normcase(reported_child["image_path"]), os.path.normcase(executable))
            self.assertEqual(reported_child["sid"], child_identity["sid"])
            child_handle = native.kernel32.OpenProcess(
                native.SYNCHRONIZE | native.PROCESS_QUERY_LIMITED_INFORMATION,
                False, child_pid)
            self.assertTrue(child_handle)
            self.assertTrue(native.kernel32.CloseHandle(job))
            job = None
            self.assertTrue(native.wait_process(info.hProcess, 3000))
            self.assertTrue(native.wait_process(child_handle, 3000))
            deadline = time.monotonic() + 3
            while native.live_descendants(info.dwProcessId) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(native.live_descendants(info.dwProcessId), [])
        finally:
            try:
                if job:
                    try:
                        native.terminate_job(job)
                    finally:
                        native.kernel32.CloseHandle(job)
            finally:
                try:
                    if info.hProcess and native.is_process_alive(info.hProcess):
                        native.kernel32.TerminateProcess(info.hProcess, 1)
                        native.wait_process(info.hProcess, 3000)
                finally:
                    for handle in (child_handle, info.hThread, info.hProcess):
                        if handle:
                            native.kernel32.CloseHandle(handle)


if __name__ == "__main__":
    unittest.main()
