"""Bound one read and its subprocesses without borrowing the host's executor."""
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager


def _windows_job(process):
    # Assign before sending any input. Closing the window terminates only our job.
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    terminate = kernel.TerminateJobObject
    terminate.argtypes = (wintypes.HANDLE, wintypes.UINT)
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    job = create(None, None)
    if not job or not assign(job, int(process._handle)):
        if job:
            close(job)
        raise OSError("Cannot contain the read process")

    def stop():
        terminate(job, 1)
        close(job)
    return stop


def _stop_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class Window:
    """The owner calls close on expiry and shutdown, including during a blocked read."""

    def __init__(self, seconds):
        self.seconds = seconds
        self.deadline = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._stopped = False
        self._stop_child = None
        self._stages = {}
        self._ended = None

    @contextmanager
    def stage(self, name):
        """Publish durations only. Never keep a path, command or error message."""
        if name not in {"git_root", "git_origin", "git_remote", "zip_listing"}:
            raise ValueError("Unknown update stage")
        with self._lock:
            self.require_time()
            started = time.monotonic()
            self._stages[name] = (started, None)
        try:
            yield
        finally:
            with self._lock:
                self._stages[name] = (started, self._ended or time.monotonic())

    def timings(self):
        with self._lock:
            now = self._ended or time.monotonic()
            return {name: round(1000 * ((end or now) - start))
                    for name, (start, end) in self._stages.items()}

    def remaining(self):
        return max(0.0, self.deadline - time.monotonic()) if not self._stopped else 0.0

    def require_time(self):
        if not self.remaining():
            raise TimeoutError

    def close(self):
        with self._lock:
            self._ended = self._ended or time.monotonic()
            self._stopped = True
            self._stop()

    def _stop(self):
        if self._stop_child:
            self._stop_child()
            self._stop_child = None

    def run(self, args, *, cwd=None, env=None, data=None, limit=2_000_000):
        self.require_time()
        windows = os.name == "nt"
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if windows else {"start_new_session": True}
        with subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE if data else subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **flags) as process:
            try:
                stop = _windows_job(process) if windows else lambda: _stop_group(process.pid)
                with self._lock:
                    self._stop_child = stop
                    self.require_time()
                if data:
                    process.stdin.write(data)
                    process.stdin.close()
                raw = process.stdout.read(limit + 1)
                if len(raw) > limit:
                    raise ValueError("Oversize response")
                if process.wait(timeout=self.remaining()) != 0:
                    raise OSError("Read failed")
                self.require_time()
                return raw.decode("utf-8")
            finally:
                with self._lock:
                    self._stop()
                if process.poll() is None:
                    process.kill()
