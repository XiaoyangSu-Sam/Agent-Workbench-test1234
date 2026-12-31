"""Copy this package as a unit. The host supplies trusted settings and presents the result."""
import asyncio
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import threading
from typing import Callable
import uuid

from .process import Window
from .session import UpdateChecks as UpdateChecks


@dataclass(frozen=True)
class Result:
    provider: str
    status: str
    detail: str = ""
    url: str = ""
    acknowledge: Callable[[], None] | None = field(default=None, repr=False)
    reason: str = ""


_VERSION = r"[0-9]{1,9}(?:\.[0-9]{1,9}){1,3}"


def _version(text):
    if not re.fullmatch(_VERSION, text):
        raise ValueError("Invalid version")
    parts = tuple(map(int, text.split(".")))
    return parts + (0,) * (4 - len(parts))


def compare_zip(names, prefix, installed, edition=None, url=""):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", prefix):
        raise ValueError("Invalid package prefix")
    if edition is not None and (type(edition) is not int or edition < 0):
        raise ValueError("Invalid edition")
    current = _version(installed)
    pattern = re.compile(re.escape(prefix) + rf"-v({_VERSION})(?:-r([0-9]{{1,9}}))?\.zip", re.I | re.ASCII)
    best = None
    for name in names:
        match = pattern.fullmatch(name)
        if match:
            candidate = (_version(match[1]), int(match[2]) if match[2] else -1, match[1])
            if best is None or candidate > best:
                best = candidate
    if best is None:
        return Result("zip", "unavailable", reason="no_matching_zip")
    version, revision, label = best
    if version == current and (revision == -1) != (edition is None):
        return Result("zip", "unavailable")
    if version > current or (version == current and edition is not None and revision > edition):
        return Result("zip", "new", "v" + label + (f" · edition {revision}" if revision >= 0 else ""), url)
    return Result("zip", "unchanged")


def git_url(origin):
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", origin):
        raise ValueError("Expected a clean HTTPS repository URL")
    return origin.removesuffix(".git")


def compare_pr(refs, state_dir, product, origin, initial_pr=None, *, window=None):
    """Only the first complete sample and an explicit acknowledgement advance the watermark."""
    repo = git_url(origin)
    if not refs:
        return Result("git", "unavailable", reason="no_visible_prs")
    if initial_pr is not None and (type(initial_pr) is not int or initial_pr < 0):
        raise ValueError("Invalid initial PR")
    newest = 0
    for line in refs.splitlines():
        row = re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\trefs/pull/([1-9][0-9]{0,12})/head", line)
        if not row:
            return Result("git", "partial")
        newest = max(newest, int(row[1]))
    key = hashlib.sha256(json.dumps([product, "git", repo]).encode()).hexdigest()
    path = Path(state_dir) / (key + ".json")

    def last_seen():
        try:
            with path.open("rb") as source:
                number = json.loads(source.read(256))["acknowledged"]
            if type(number) is int and number >= 0:
                return max(number, initial_pr or 0)
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            pass
        return initial_pr

    def remember():
        if (last_seen() or 0) >= newest:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        temp.write_text(json.dumps({"acknowledged": newest}), encoding="ascii")
        if baseline and window:
            window.require_time()
        temp.replace(path)
        if (last_seen() or 0) < newest:
            raise OSError("The update acknowledgement could not be verified.")

    previous = last_seen()
    baseline = previous is None
    if baseline:
        remember()
        return Result("git", "baseline")
    if newest <= previous:
        return Result("git", "unchanged")
    return Result("git", "new", f"New pull request #{newest}", f"{repo}/pull/{newest}", remember)


class StartupCheck:
    """One worker per start. Claim and close on the host event loop."""

    def __init__(self, seconds=5):
        self.seconds = seconds
        self.status = "suppressed"
        self.elapsed_ms = 0
        self.provider = ""
        self.reason = ""
        self.window = None
        self._timer = None
        self._claimed = False
        self._result = None
        self._done = asyncio.Event()

    def start(self, reader):
        if self.window:
            return
        loop = asyncio.get_running_loop()
        self.window = Window(self.seconds)
        self.status = "checking"
        self._timer = loop.call_later(self.seconds, self.close, "timed_out")

        def finish(result):
            if self._done.is_set():
                return
            if not self.window.remaining():
                self.close("timed_out")
                return
            self.status = result.status
            self.provider = result.provider
            self.reason = result.reason
            self.elapsed_ms = round((self.seconds - self.window.remaining()) * 1000)
            self._timer.cancel()
            self.window.close()
            self._result = result
            self._done.set()

        def worker():
            try:
                result = reader(self.window)
            except TimeoutError:
                result = Result("", "timed_out")
            except Exception:
                result = Result("", "unavailable")
            try:
                loop.call_soon_threadsafe(finish, result)
            except RuntimeError:
                pass  # The host already shut down.

        try:
            threading.Thread(target=worker, name="startup-update", daemon=True).start()
        except RuntimeError:
            self.close("unavailable")

    async def wait(self):
        """Observe the existing bounded read without consuming the notification."""
        if self.window:
            await self._done.wait()

    async def claim(self):
        if not self.window or self._claimed:
            return None
        await self._done.wait()
        # Only the source read has a deadline. A cold browser can arrive later.
        if self._claimed:
            return None
        self._claimed = True
        if self.status == "new":
            return self._result
        return None

    def close(self, reason="suppressed"):
        self._claimed = True
        if self._timer:
            self._timer.cancel()
        if self.window:
            self.window.close()
        if not self._done.is_set():
            self.status = reason
            if reason == "timed_out":
                self.elapsed_ms = round(self.seconds * 1000)
            self._done.set()
