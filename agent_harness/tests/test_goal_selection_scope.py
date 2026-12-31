"""Scope, local approval and visible results of selecting project tests."""
import asyncio
import json

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.files import FileTools
from agent_harness.runtime.project_rules import ProjectRules
from agent_harness.runtime.task_scope import TaskScope
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_runtime import wait_approval


def test_all_selected_files_obey_corrections_and_nested_project_guidance(settings):
    root = settings.workspace
    (root / "current").mkdir()
    selected = {"test_files": ["current/test_meter.py"]}
    scope = TaskScope([], ["Only in prior-dir.", "Switch to current. Protect current/private."], root)
    scope.validate("verify_goal_project", selected, "execute")
    for path in ("prior-dir/test_old.py", "outside/test_count.py", "current/private/test_old.py"):
        with pytest.raises(HarnessError, match="target"):
            scope.validate("verify_goal_project", {"test_files": [*selected["test_files"], path]}, "execute")
    nested = root / "current/AGENTS.md"
    nested.write_text("Measure the current volume.")
    rules = ProjectRules(FileTools(root, settings.state_dir), "Check volume.", 24000)
    rules.sent, _ = rules.load()
    rules.select("verify_goal_project", selected)
    with pytest.raises(HarnessError, match="AGENTS"):
        rules.check()
    rules.sent, text = rules.load()
    assert "current/AGENTS.md" in text
    rules.check()
    nested.write_text("Measure the current volume twice.")
    with pytest.raises(HarnessError, match="AGENTS"):
        rules.check()


@pytest.mark.parametrize("allow", [False, True])
def test_focused_goal_approves_exact_command_and_reports_only_selected_work(settings, skills, allow):
    selected = "test_volume.py"
    (settings.workspace / selected).write_text(
        "import unittest\nclass Jug(unittest.TestCase):\n"
        "    def test_volume(self): self.assertEqual(2 * 5, 10)\n")
    (settings.workspace / "test_clock.py").write_text(
        "import unittest\nclass Clock(unittest.TestCase):\n"
        "    def test_clock(self): self.fail('Unrelated clock was executed')\n")
    states = []

    async def reply(messages, names, config):
        system = messages[0]["content"]
        states.append(json.JSONDecoder().raw_decode(system.split("Current goal data (JSON)\n", 1)[1])[0])
        if len(states) == 1:
            return tool("verify_goal_project", test_files=[selected])
        return tool("update_goal", status="complete", reason="The selected volume check passed.",
                    result="Volume 10\nBearer private-placeholder")

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="all")["id"]
            rid = (await manager.goals.handle(sid, "/goal --local Check the jug volume."))["run_id"]
            approval_id = await wait_approval(manager, rid)
            preview = manager.run(rid)["pending_delivery_approval"]
            assert preview["cwd"] == str(settings.workspace)
            assert selected in preview["argv"] and "discover" not in preview["argv"]
            manager.decide(rid, approval_id, allow)
            await asyncio.wait_for(manager.tasks[rid], 40)
            return manager.store.run(rid), manager.store.session(sid)["messages"]
        finally:
            await manager.close()

    run, messages = asyncio.run(scenario())
    events = run["events"]
    verifications = [e["data"] for e in events if e["type"] == "tool_started"
                     and e["data"]["name"] == "verify_goal_project"]
    if not allow:
        assert run["error"]["code"] == "approval_denied" and not verifications
        assert not any(e["type"] == "assistant" for e in events)
        return
    assert len(verifications) == 1 and run["status"] == "completed", run["error"]
    receipt = states[-1]["delivery"]["verification"]
    assert receipt["passed_tests"] == 1 and selected in json.dumps(receipt)
    assert messages[-1]["content"] == "Volume 10\nBearer [REDACTED]"
    assert [e["data"]["content"] for e in events if e["type"] == "assistant"] == [messages[-1]["content"]]
