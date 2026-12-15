"""Windows-only TEST_ONLY broker fixture. No caller-provided code or paths."""
import ctypes
import subprocess
import sys
import time

from agenthub_host.windows import _native


# Before the one-byte gate, even an unassigned bootstrap can only read or exit
# on EOF. Python isolated mode and -S suppress site hooks. A second process
# exercises tree termination, not just Popen.terminate().
_CHILD = """
import subprocess, sys, time
if sys.stdin.buffer.read(1) != b'G':
    sys.exit(42)
delay, mode = sys.argv[1:]
if mode == 'tree':
    child = subprocess.Popen([sys.executable, '-I', '-S', '-c', 'import time;time.sleep(30)'],
                             stdin=subprocess.DEVNULL)
time.sleep(int(delay) / 1000)
sys.exit(17 if mode == 'fail' else 0)
"""


def observe(identity):
    """Read-only root process observation. Lack of access is not death."""
    if not identity:
        return "UNKNOWN"
    api = _native()
    handle = api.kernel32.OpenProcess(api.PROCESS_QUERY_LIMITED_INFORMATION | 0x100000,
                                      False, identity["pid"])  # SYNCHRONIZE
    if not handle:
        return "GONE" if ctypes.get_last_error() == 87 else "UNKNOWN"
    try:
        # Identity may arrive from the local gate (int) or from a signed host
        # observation (decimal text); compare the same textual form.
        if str(api.measure_process(handle)["creation_ticks"]) != str(identity["creation_ticks"]):
            return "PID_REUSED"
        return "EXITED" if api.wait_process(handle, 0) else "ALIVE"
    except OSError:
        return "UNKNOWN"
    finally:
        api.kernel32.CloseHandle(handle)


class FixtureJob:
    def __init__(self, delay_ms, mode):
        self.api = _native()
        self.job, _ = self.api.create_job(kill_on_close=True)
        self.child = None
        try:
            self.child = subprocess.Popen(
                [sys._base_executable, "-I", "-S", "-c", _CHILD, str(delay_ms), mode],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            handle = int(self.child._handle)
            self.api.assign_process_to_job(self.job, handle)
            ticks = self.api.measure_process(handle)["creation_ticks"]
            self.identity = dict(pid=self.child.pid, creation_ticks=ticks)
        except BaseException:
            self.close()
            raise

    def start(self):
        self.child.stdin.write(b"G")
        self.child.stdin.close()

    def active(self):
        return self.api.job_active_processes(self.job)

    def stop(self):
        self.api.terminate_job(self.job)
        self.child.wait(timeout=3)
        deadline = time.monotonic() + 3
        while self.active():
            if time.monotonic() >= deadline:
                raise TimeoutError("tree still active")
            time.sleep(.01)

    def close(self):
        self.api.kernel32.CloseHandle(self.job)
        if self.child:
            self.child.stdin.close()
            self.child.wait(timeout=4)
