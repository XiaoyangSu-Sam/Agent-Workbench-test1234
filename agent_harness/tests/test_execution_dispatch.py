import asyncio
import json
import sys

import pytest

from agent_harness.runtime.manager import RunManager
from agent_harness.store import Store
from agent_harness.tests.test_runtime import wait_approval


class OneCommand:
    def __init__(self, config):
        self.sent = False

    async def complete(self, messages, schemas, emit, tools=True):
        if self.sent:
            return {"role": "assistant", "content": "No further actions requested."}
        self.sent = True
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": "probe", "type": "function", "function": {
                "name": "run_command", "arguments": json.dumps({"argv": [sys.executable, "probe.py"]})}}]}


@pytest.mark.parametrize("once", [False, True], ids=["revoked-chat-grant", "approved-once"])
def test_queued_command_checks_the_permission_used_for_dispatch(settings, skills, once):
    marker = settings.workspace / "marker.txt"
    (settings.workspace / "probe.py").write_text("with open('marker.txt', 'a') as f: f.write('x')\n")
    store = Store(settings.state_dir / "runs.sqlite3")
    session = store.create_session(approval_mode="execution")["id"]
    if not once:
        store.set_execution_approval(session, True)

    async def scenario():
        queued = asyncio.Event()

        class WorkspaceLock(asyncio.Lock):
            async def acquire(self):
                if self.locked():
                    queued.set()
                return await super().acquire()

        manager = RunManager(settings, store, skills, OneCommand)
        manager.workspace_lock = WorkspaceLock()
        async with manager.workspace_lock:
            run = manager.start(session, "Run probe.py once.")
            if once:
                manager.decide(run, await wait_approval(manager, run), True)
            # The decision is complete, but the command is still waiting for the workspace.
            await asyncio.wait_for(queued.wait(), 5)
            assert not marker.exists()
            if not once:
                assert store.execution_allowed(session)
                store.set_execution_approval(session, False)
        await asyncio.wait_for(manager.tasks[run], 10)
        return store.run(run)["events"]

    events = asyncio.run(scenario())
    assert not store.execution_allowed(session)
    assert sum(e["type"] == "approval_required" for e in events) == int(once)
    result, = [e["data"] for e in events if e["type"] == "tool_result" and e["data"]["name"] == "run_command"]
    if once:
        assert result["ok"] and result["result"]["exit_code"] == 0
        assert marker.read_text() == "x"
    else:
        assert not result["ok"] and result["error"]["code"] in {"approval_changed", "authorization_blocked"}
        assert not marker.exists()
