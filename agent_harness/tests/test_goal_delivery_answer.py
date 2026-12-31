"""Local Goals with a scripted model, real verification and the public conversation history."""
import asyncio
import json

import pytest

from agent_harness.tests.test_goals import make_manager, tool


def local_goal(settings, skills, objective, reply):
    settings.execution.max_steps = 2

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = (await manager.goals.handle(sid, "/goal --local " + objective))["run_id"]
            await asyncio.wait_for(manager.tasks[rid], 20)
            return manager.store.run(rid), manager.goals.get(sid), manager.store.session(sid)["messages"]
        finally:
            await manager.close()

    return asyncio.run(scenario())


@pytest.mark.parametrize("passes", [True, False], ids=["verified", "failed-check"])
def test_goal_publishes_requested_answer_only_after_verification(settings, skills, passes):
    objective = "Check the kiln schedule and return both firing times, one per line."
    answer = "Morning firing — 08:15\nEvening firing — 18:45"
    reason = "Both firing times match the workshop schedule."
    evening = "18:45" if passes else "17:30"
    (settings.workspace / "kiln.py").write_text(f"times = ('08:15', '{evening}')\n")
    (settings.workspace / "test_kiln.py").write_text(
        "import unittest\nfrom kiln import times\n\n"
        "class Schedule(unittest.TestCase):\n"
        "    def test_firings(self):\n"
        "        print('runner diagnostic 718')\n"
        "        self.assertEqual(times, ('08:15', '18:45'))\n")
    actions = [
        tool("verify_goal_project"),
        tool("update_goal", status="complete", reason=reason, result=answer),
    ]

    async def reply(messages, names, config):
        return actions.pop(0) if actions else tool("update_goal", status="blocked", reason="Check the kiln schedule.")

    run, goal, messages = local_goal(settings, skills, objective, reply)
    results = [e["data"] for e in run["events"] if e["type"] == "tool_result"]
    assert results[0]["result"]["receipt"]["status"] == ("passed" if passes else "failed")
    assert results[1]["ok"] and results[1]["result"]["recorded"] is passes
    history = [m["content"] for m in messages if m["role"] == "assistant" and m.get("content")]
    visible = [e["data"]["content"] for e in run["events"] if e["type"] == "assistant"]
    if passes:
        assert run["status"] == "completed" and goal["status"] == "complete"
        assert messages[-1]["role"] == "assistant" and answer in messages[-1]["content"]
        assert answer in visible[-1]
        assert "runner diagnostic 718" not in history[-1] + visible[-1]
    else:
        assert goal["status"] == "blocked"
        assert all(answer not in text for text in history + visible)


def test_corrected_goal_plan_clears_prior_error_without_counting_as_work(settings, skills):
    states = []

    async def reply(messages, names, config):
        system = next(m["content"] for m in messages if m["role"] == "system")
        payload = system.split("Current goal data (JSON)\n", 1)[1]
        states.append(json.JSONDecoder().raw_decode(payload)[0])
        if len(states) == 1:
            return tool("update_goal", status="drafting", phase="outline")
        if len(states) == 2:
            return {"role": "assistant", "content": "I will revise the plan."}
        return tool("update_goal", status="active", phase="outline", reason="Preparing the catalog.",
                    next_step=f"Inspect shelf {len(states)}.")

    run, goal, _ = local_goal(settings, skills, "Prepare a catalog of the ceramics shelves.", reply)
    results = [e["data"] for e in run["events"] if e["type"] == "tool_result"]
    assert not results[0]["ok"] and results[1]["result"]["recorded"]
    assert [s["rounds"] for s in states[:4]] == [1, 1, 2, 2]
    assert states[2]["reason"] and states[3]["reason"] == ""
    assert states[3]["next_step"] == "Inspect shelf 3."
    assert goal["status"] == "blocked" and goal["rounds"] == 3


def test_argument_correction_cannot_remove_an_independent_blocker(settings, skills):
    states = []
    obstacle = "An operator decision about kiln access is still needed."
    actions = [
        tool("update_goal", status="complete", reason="Draft.", result="x" * 2001),
        tool("update_goal", status="blocked", reason=obstacle),
        tool("update_goal", status="active", phase="inspection", next_step="Read the safety notes."),
    ]

    async def reply(messages, names, config):
        payload = messages[0]["content"].split("Current goal data (JSON)\n", 1)[1]
        states.append(json.JSONDecoder().raw_decode(payload)[0])
        return actions.pop(0) if actions else tool("update_goal", status="blocked", reason=obstacle)

    run, goal, _ = local_goal(settings, skills, "Inspect the kiln access controls.", reply)
    error = next(e["data"]["error"] for e in run["events"] if e["type"] == "tool_result")
    assert error["code"] == "invalid_tool_arguments" and "2000" in error["message"]
    assert states[2]["reason"] == states[3]["reason"] == obstacle
    assert goal["status"] == "blocked" and goal["reason"] == obstacle
