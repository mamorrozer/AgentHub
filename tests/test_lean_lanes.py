import concurrent.futures as futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from agenthub_orchestration import lean_native
from agenthub_orchestration.lean import run
from agenthub_orchestration.lean_schedule import Schedule
from agenthub_workers import storage


class LaneTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.locks = [self.root/name for name in ("doubao-native-single", "doubao-native")]

    def test_contention_does_not_break_later_exclusion(self):
        with patch.object(storage, "_lock_handle", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError), storage.path_lock(self.locks[0]):
                self.fail()
        with patch.object(storage, "_lock_handle", wraps=storage._lock_handle) as acquire:
            with storage.path_lock(self.locks[0]), storage.path_lock(self.locks[0]):
                self.assertEqual(acquire.call_count, 1)
            with storage.path_lock(self.locks[0]):
                self.assertEqual(acquire.call_count, 2)

    def test_real_process_lock_busy_then_available(self):
        script = """from agenthub_workers.storage import path_lock
import sys
with path_lock(sys.argv[1]):
    print("held",flush=True)
    sys.stdin.readline()
"""
        env = dict(os.environ, PYTHONPATH=str(Path(storage.__file__).resolve().parents[1]))
        with subprocess.Popen([sys.executable, "-c", script, str(self.locks[0])],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), b"held")
                for _ in range(2):
                    with self.assertRaises(TimeoutError), storage.path_lock(self.locks[0], blocking=False):
                        self.fail()
                with lean_native.native_lane(self.root, "doubao", True, 0) as lane:
                    self.assertEqual(lane, "doubao-native")
            finally:
                child.communicate(b"\n", timeout=10)
        with lean_native.native_lane(self.root, "doubao", True, 0) as lane:
            self.assertEqual(lane, "doubao-native-single")

    def test_wait_is_local_bounded_and_releases(self):
        entered, resume = threading.Event(), threading.Event()
        def hold():
            with storage.path_lock(self.locks[0]), storage.path_lock(self.locks[1]):
                entered.set()
                resume.wait(5)
        with futures.ThreadPoolExecutor(2) as pool:
            held = pool.submit(hold)
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaisesRegex(TimeoutError,"lane"), lean_native.native_lane(
                        self.root,"doubao",True,0.02):
                    self.fail()
                with patch.object(lean_native.time, "sleep", side_effect=lambda _: (resume.set(),held.result(2))):
                    with lean_native.native_lane(self.root, "doubao", True, 2) as lane:
                        self.assertEqual(lane, "doubao-native-single")
            finally:
                resume.set()
                held.result(3)

    def test_never_retry_body_and_never_switch_provider(self):
        with self.assertRaisesRegex(TimeoutError, "from worker"):
            with lean_native.native_lane(self.root,"doubao",False,1) as lane:
                self.assertEqual(lane, "doubao-native")
                raise TimeoutError("from worker")
        with lean_native.native_lane(self.root,"wb-cn",False,1) as lane:
            self.assertEqual(lane, "wb-cn-native")

    def test_two_single_controllers_overlap_third_respects_shared_quota(self):
        # Test the whole path, including quota debit and restart, without a provider.
        db = Schedule(self.root/"cooldown.sqlite")
        now = time.time()
        db.snapshot.write_text(json.dumps(dict(doubao=dict(
            observed_at=now-1,expires_at=now+60,remaining=2))))
        job = dict(goal="module", harness="native", mode="SINGLE", max_repairs=0,
                   baseline_test="old", workers=["doubao-dsflash"],
                   inputs={"old":"keep", "module":"old"}, tasks={"module":"change"},
                   leader_plan=dict(strategy="api",risks="risk",acceptance="check"),
                   check=[sys.executable,"-c","from pathlib import Path;assert Path('module').read_text()=='ok'"])
        folders = [self.root/f"run-{i}" for i in range(3)]
        for folder in folders:
            folder.mkdir()
        both_started = threading.Barrier(2, timeout=8)
        def edit(work, *args):
            both_started.wait()
            (work/"module").write_text("ok")
            return "done", {}
        with patch.object(lean_native, "launch", side_effect=edit) as worker:
            with futures.ThreadPoolExecutor(3) as pool:
                results = list(pool.map(lambda f:run(f,job,limit=1), folders))
            self.assertEqual(sorted(r["status"] for r in results),
                             ["BLOCKED","CHECK_EXIT_ZERO","CHECK_EXIT_ZERO"], results)
            lanes = set()
            for folder, row in zip(folders,results):
                self.assertEqual(run(folder)["status"],row["status"])
                if row["status"] == "BLOCKED":
                    self.assertEqual((row["attempts"],row["remaining"]),(0,1))
                    self.assertIn("quota",row["reason"])
                else:
                    event, = json.loads((folder/"attempts.json").read_bytes())
                    self.assertGreaterEqual(event["queue_seconds"],0)
                    lanes.add(event["lane"])
            self.assertEqual(lanes,{p.name for p in self.locks})
            self.assertEqual(worker.call_count,2)
