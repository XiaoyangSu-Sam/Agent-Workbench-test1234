import asyncio
import hashlib
import json

from agent_harness.tests.test_agent_profiles import markdown
from agent_harness.tests.test_goals import make_manager, tool


def test_goal_receipts_survive_compaction_and_round_changes(settings, skills):
    settings.execution.approval_mode = "trusted"
    settings.execution.max_steps = 2
    settings.execution.max_context_chars = 15000
    objective = "Fix mileage.py so distance returns the total for both days."
    source = b"def distance(first, second):\n    return first\n\n# " + b"Trip records. " * 1800
    (settings.workspace / "mileage.py").write_bytes(source)
    (settings.workspace / "test_mileage.py").write_text(
        "import unittest\nfrom mileage import distance\n\n"
        "class Mileage(unittest.TestCase):\n"
        "    def test_both_days(self):\n        self.assertEqual(distance(3, 5), 8)\n",
        encoding="utf-8",
    )
    actions = [
        tool("verify_goal_project"),
        tool("read_file", path="mileage.py"),
        tool("edit_file", path="mileage.py", old_text="return first", new_text="return first + second",
             expected_sha256=hashlib.sha256(source).hexdigest()),
        tool("verify_goal_project"),
        tool("update_goal", status="complete", reason="Both days now count. The regression confirms 3 + 5 = 8."),
    ]
    states = []

    async def reply(messages, names, config):
        system = next(m["content"] for m in messages if m["role"] == "system")
        payload = system.split("Current goal data (JSON)\n", 1)[1]
        states.append(json.JSONDecoder().raw_decode(payload)[0])
        return actions.pop(0)

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            manager.profiles.save(markdown("trip-worker", {"tools": ["Read", "Edit", "Bash"]}))
            sid = manager.create_session(role_id="trip-worker")["id"]
            rid = (await manager.goals.handle(sid, "/goal --local " + objective))["run_id"]
            await manager.tasks[rid]
            run = manager.store.run(rid)
            goal = manager.goals.get(sid)
            assert run["status"] == "completed" and goal["status"] == "complete", run["error"]
            assert [s["rounds"] for s in states] == [1, 1, 2, 2, 3]
            assert all(s["objective"] == objective and s["scope"] == "local" for s in states)
            events = run["events"]
            read = next(i for i, e in enumerate(events) if e["type"] == "tool_result" and e["data"]["name"] == "read_file")
            edit = next(i for i, e in enumerate(events) if e["type"] == "tool_started" and e["data"]["name"] == "edit_file")
            assert any(e["type"] == "context_compacted" for e in events[read:edit])
            results = manager.store.tool_results(rid)
            assert [e["name"] for e in results] == [
                "verify_goal_project", "read_file", "edit_file", "verify_goal_project", "update_goal",
            ]
            failed, passed = [e["result"]["receipt"] for e in results if e["name"] == "verify_goal_project"]
            assert failed["exit_code"] == 1 and failed["status"] == "failed"
            diagnosis = states[2]["previous_failure_for_diagnosis"]
            assert diagnosis["receipt"] == failed["id"] and "test_both_days" in diagnosis["output_excerpt"]
            assert states[2]["delivery"]["verification"]["id"] == failed["id"]
            assert states[3]["delivery"]["verification"] is None
            assert states[3]["previous_failure_for_diagnosis"] == diagnosis
            assert passed["status"] == "passed" and passed["passed_tests"] == 1
            assert passed["revision"] != failed["revision"] and passed["id"] != failed["id"]
            assert "previous_failure_for_diagnosis" not in states[4]
            assert states[4]["delivery"]["ready"] and results[-1]["result"]["recorded"]
            for field in ("id", "status", "passed_tests", "revision", "detail"):
                assert states[4]["delivery"]["verification"][field] == passed[field]
        finally:
            await manager.close()

    asyncio.run(scenario())
