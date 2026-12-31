"""Optional host-neutral coordination. Call from one running asyncio event loop."""
import asyncio


class UpdateChecks:
    """One launch route, one active read. The host supplies a trusted reader callback."""

    def __init__(self, channel, reader, *, enabled=True):
        if channel not in ("git", "zip"):
            raise ValueError("Unknown update route")
        self.channel = channel
        self._reader = reader
        self.current = None
        self.check_id = 0
        self._lock = asyncio.Lock()
        self._notice = None
        self._dismissed = False
        self._saved = False
        self._enabled = enabled
        self._begin()

    def _begin(self):
        from . import StartupCheck
        if not self._enabled or (self.current and self.current.status == "checking"):
            return
        self.check_id += 1
        self._notice = None
        self._dismissed = False
        self._saved = False
        self.current = StartupCheck(seconds=20 if self.channel == "git" else 5)
        self.current.start(self._reader)

    async def status(self, wait=False):
        if wait and self.current:
            await self.current.wait()
        check = self.current
        if not self._enabled:
            return {"provider": self.channel, "status": "suppressed", "reason": "disabled",
                    "elapsed_ms": 0, "complete": False, "check_id": self.check_id}
        state = {"status": check.status, "provider": self.channel, "elapsed_ms": check.elapsed_ms,
                 "complete": check.status in {"baseline", "new", "unchanged"}, "check_id": self.check_id}
        timings = check.window.timings()
        if timings:
            state["timings_ms"] = timings
        if check.reason:
            state["reason"] = check.reason
        if self._dismissed:
            state["dismissed"] = True
        return state

    async def recheck(self):
        async with self._lock:
            self._begin()
            return await self.status()

    async def claim(self, check_id, *, busy=False):
        """Separate the optional one-time pulse from the reusable, passive label."""
        current = self.current
        if not self._enabled or check_id != self.check_id:
            return {"stale": True}
        first = await current.claim()
        if current is not self.current or self._dismissed or not self._enabled:
            return {"stale": True}
        if first:
            self._notice = first
        notice = self._notice
        if not notice:
            return {}
        return {"provider": notice.provider, "detail": notice.detail, "url": notice.url,
                "pulse": bool(first) and not busy}

    def dismiss(self, check_id):
        if not self._enabled or check_id != self.check_id or self.current.status != "new":
            return False
        self._dismissed = True
        return True

    async def viewed(self, check_id):
        async with self._lock:
            if not self._enabled or check_id != self.check_id or not self._notice:
                return False
            if self._dismissed:
                return self._saved
            if self._notice.acknowledge:
                try:
                    await asyncio.to_thread(self._notice.acknowledge)
                except (OSError, ValueError):
                    return False
            self._saved = True
            self._dismissed = True
            return True

    def close(self):
        self._enabled = False
        self._notice = None
        if self.current:
            self.current.close()
