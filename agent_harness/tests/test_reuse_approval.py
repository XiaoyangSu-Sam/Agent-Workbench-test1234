"""Ordinary chat with a scripted planner and reviewer, real commands and one-off approvals."""
import asyncio
import json
import sys
from collections import deque

import pytest

from agent_harness.tests.test_feature_delivery import prepare, run, verdict, write
from agent_harness.tests.test_goals import make_manager, tool


@pytest.mark.parametrize("rerun", [False, True], ids=["reuse-receipt", "explicit-rerun"])
def test_verified_baseline_saves_one_command_and_approval_only_when_reused(settings, skills, rerun):
    prompt = "Add a CLI feature in labels.py for the long option. Preserve the short option."
    original = "print('Wed')\n"
    updated = "import sys\nprint('Wednesday' if sys.argv[1] == 'long' else 'Wed')\n"
    argv = [sys.executable, "-B", "labels.py"]
    short = {"behavior": "Print the short label", "argv": [*argv, "short"], "expected": "Wed"}
    long = {"behavior": "Print the long label", "argv": [*argv, "long"], "expected": "Wednesday"}
    read, plan = prepare(settings, [short], "labels.py", long, original)
    actions = deque([read, run(short), plan])
    packets = []
    verified = []

    async def reply(messages, names, config):
        if not names:
            return {"role": "assistant", "content": verdict(packets)(messages)}
        if not actions and not verified:
            result = json.loads(messages[-1]["content"])["result"]
            assert result["before_edit"] == [] and result["after_edit"] == [long, short]
            baseline, = result["verified"]
            assert baseline["behavior"] == short["behavior"] and baseline["phase"] == "baseline"
            assert baseline["receipt"]
            verified.append(baseline["receipt"])
            if rerun:
                actions.append(run(short))
            actions.extend([write(updated, original, "labels.py"), run(long), run(short)])
        if not actions:
            return {"role": "assistant", "content": "Ready."}
        name, args = actions.popleft()
        return tool(name, **args)

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            session = manager.create_session(approval_mode="execution")["id"]
            key = manager.start(session, prompt)
            task = manager.tasks[key]
            while not task.done():
                pending = manager.approvals.get(key)
                if pending and not pending.future.done():
                    manager.decide(key, pending.id, True)
                await asyncio.wait({task}, timeout=0.01)
            await task
            assert not manager.store.execution_allowed(session)
            return manager.store.run(key)
        finally:
            await manager.close()

    state = asyncio.run(asyncio.wait_for(scenario(), 30))
    assert state["status"] == "completed", state["error"]
    events = state["events"]
    approvals = [e["data"] for e in events if e["type"] == "approval_required"]
    commands = [e["data"] for e in events if e["type"] == "tool_result" and e["data"]["name"] == "run_command"]
    expected = [short] * (2 if rerun else 1) + [long, short]
    assert [a["arguments"]["argv"] for a in approvals] == [case["argv"] for case in expected]
    assert [a["call_id"] for a in approvals] == [c["call_id"] for c in commands]
    assert len({a["approval_id"] for a in approvals}) == len(expected)
    assert len({c["result"]["attempt_id"] for c in commands}) == len(expected)
    assert [c["result"]["stdout"].strip() for c in commands] == [case["expected"] for case in expected]
    packet, = packets
    candidate, protected = packet["observations"]
    assert [candidate["actual"], protected["actual"]] == ["Wednesday", "Wed"]
    receipt = protected["baseline"]["receipt"]
    assert (receipt == verified[0]) is (not rerun)
    if rerun:
        assert receipt == commands[1]["receipt"]
