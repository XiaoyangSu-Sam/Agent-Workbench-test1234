"""Local Goal recovery with scripted model responses, real commands and one-off approvals."""
import asyncio
import json
import sys

import pytest

from agent_harness.runtime.progress import Progress
from agent_harness.tests.test_goals import make_manager, tool


def goal_data(messages):
    payload = messages[0]["content"].split("Current goal data (JSON)\n", 1)[1]
    return json.JSONDecoder().raw_decode(payload)[0]


@pytest.mark.parametrize("case", ["pause", "restart", "changed", "corrected"])
def test_resume_between_verification_and_visible_delivery(settings, skills, case):
    settings.execution.max_steps = 2
    root = settings.workspace
    (root / "record.py").write_text(
        "with open('inventory.txt', 'a') as stream: stream.write('A')\n"
        "print('One shelf recorded')\n")
    (root / "test_inventory.py").write_text(
        "import unittest\nfrom pathlib import Path\n"
        "class Shelves(unittest.TestCase):\n"
        "    def test_inventory(self):\n"
        "        value = Path('inventory.txt').read_text()\n"
        "        self.assertEqual(value, 'A')\n"
        "        print('Shelf ' + value + ' confirmed')\n")
    objective = "Record shelf A once and return the exact confirmation line from its inventory test."
    answer = "Shelf A confirmed"
    actions = [tool("run_command", argv=[sys.executable, "-B", "record.py"]),
               tool("verify_goal_project", test_files=["test_inventory.py"])]

    async def scenario():
        waiting = asyncio.Event()
        decisions = []

        async def begin(messages, names, config):
            if actions:
                return actions.pop(0)
            assert goal_data(messages)["delivery"]["ready"]
            waiting.set()
            await asyncio.Event().wait()

        first = make_manager(settings, skills, begin)
        try:
            sid = first.create_session(approval_mode="execution")["id"]
            rid = (await first.goals.handle(sid, "/goal --local " + objective))["run_id"]
            while not waiting.is_set():
                assert not first.tasks[rid].done(), first.store.run(rid)["error"]
                if (pending := first.approvals.get(rid)) and not pending.future.done():
                    decisions.append(pending.id)
                    first.decide(rid, pending.id, True)
                await asyncio.sleep(0.01)
            assert len(set(decisions)) == 2
            receipt = first.store.tool_results(rid)[-1]["result"]["receipt"]
            if case != "restart":
                await first.goals.handle(sid, "/goal pause")
            assert not any(e["type"] == "assistant" for e in first.store.run(rid)["events"])
        finally:
            await first.close()

        states = []
        stale = case in {"changed", "corrected"}

        async def finish(messages, names, config):
            if "update_goal" not in names:
                return {"role": "assistant", "content": "Understood."}
            states.append(goal_data(messages))
            if len(states) > 1:
                return tool("update_goal", status="blocked", reason="A current inventory check is missing.")
            check = states[0]["delivery"]["verification"]
            return tool("update_goal", status="complete", reason="The selected inventory check passed.",
                        result=answer if stale else check["stdout_excerpt"])

        resumed = make_manager(settings, skills, finish)
        try:
            if case == "changed":
                (root / "inventory.txt").write_text("B")
            elif case == "corrected":
                correction = resumed.start(sid, "Also check shelf B before returning the confirmation.")
                await resumed.tasks[correction]
            if case == "restart":
                await resumed.goals.recover()
                current = rid
            else:
                current = (await resumed.goals.handle(sid, "/goal resume"))["run_id"]
            await resumed.tasks[current]
            state = states[0]
            run = resumed.store.run(current)
            assert (root / "inventory.txt").read_text() == ("B" if case == "changed" else "A")
            assert not resumed.store.execution_allowed(sid)
            approvals = [e["data"]["approval_id"] for e in run["events"] if e["type"] == "approval_required"]
            assert approvals == (decisions if case == "restart" else [])
            visible = [e["data"]["content"] for e in run["events"] if e["type"] == "assistant"]
            if stale:
                assert not state["delivery"]["ready"] and state["delivery"]["verification"] is None
                assert answer not in json.dumps(state) and answer not in visible
                assert resumed.goals.get(sid)["status"] == "blocked"
                update = next(e for e in resumed.store.tool_results(current) if e["name"] == "update_goal")
                assert update["result"]["recorded"] is False
            else:
                assert state["delivery"]["ready"] and not state["reason"]
                check = state["delivery"]["verification"]
                assert check["id"] == receipt["id"] and check["test_files"] == ["test_inventory.py"]
                assert state["historical_command_stdout_only"] == "One shelf recorded"
                assert "result" in state["next_step"] and "update_goal" in state["next_step"]
                assert run["status"] == "completed" and visible == [answer]
                assert resumed.store.session(sid)["messages"][-1]["content"] == answer
        finally:
            await resumed.close()

    asyncio.run(asyncio.wait_for(scenario(), 25))


def test_repeated_goal_plans_and_unchanged_reads_leave_room_for_a_new_observation():
    progress = Progress("Check the inventory.", [])
    read = {"ok": True, "result": {"path": "inventory.txt", "sha256": "first", "content": "A"}}
    progress.observe("read_file", {}, read)
    for n in range(2):
        progress.observe("update_goal", {"status": "active", "next_step": f"Review {n}."}, {"ok": True})
        progress.observe("read_file", {}, read)
    assert progress.stale == 2 and "receipt" in progress.guidance() and not progress.exhausted()
    progress.observe("read_file", {}, {"ok": True, "result": {**read["result"], "sha256": "second", "content": "B"}})
    assert not progress.stale and not progress.remaining()
