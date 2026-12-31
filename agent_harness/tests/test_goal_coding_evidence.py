"""Exercise build, test, receipt and completion together using disposable workspaces."""
import asyncio
import hashlib
import json

import pytest

from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_goal_delivery import attach, call, configure, grant, release


ORIGINAL = "def render(value):\n    return str(value)\n"
PRODUCT = "def render(value, double=False):\n    return str(value*2 if double else value)\n"
CASES = """import unittest
from item import render
class TestRender(unittest.TestCase):
    def test_option(self):
        self.assertEqual(render(7, double=True), '14')
"""
PROTECTED = "    def test_default(self):\n        self.assertEqual(render(7), '7')\n"


@pytest.mark.parametrize("include_default", [False, True])
def test_local_goal_checks_actual_default_coverage_across_rounds(settings, skills, include_default):
    settings.execution.approval_mode = "trusted"
    settings.execution.max_steps = 2
    (settings.workspace / "item.py").write_bytes(ORIGINAL.encode())
    instructions = "Add an optional doubling feature to item.py and preserve the default behavior."
    actions = [
        tool("read_file", path="item.py"),
        tool("write_file", path="test_item.py", content=CASES + (PROTECTED if include_default else "")),
        tool("write_file", path="item.py", content=PRODUCT,
             expected_sha256=hashlib.sha256(ORIGINAL.encode()).hexdigest()),
        tool("verify_goal_project"),
        tool("update_goal", status="complete", reason="The unit tests passed, including the default."),
    ]

    async def reply(messages, names, config):
        return actions.pop(0) if actions else tool("update_goal", status="blocked", reason="Default mode still unchecked.")

    async def scenario():
        manager = make_manager(settings, skills, reply)
        sid = manager.create_session()["id"]
        rid = (await manager.goals.handle(sid, "/goal --local " + instructions))["run_id"]
        await manager.tasks[rid]
        record = manager.run(rid)
        goal = manager.goals.get(sid)
        assert goal["rounds"] >= 3
        results = [e["data"] for e in record["events"] if e["type"] == "tool_result"]
        receipt = next(r["result"]["receipt"] for r in results if r["name"] == "verify_goal_project")
        assert receipt["exit_code"] == 0
        assert receipt["passed_tests"] == 1 + include_default
        assert (receipt["status"] == "passed") == include_default
        assert (goal["status"] == "complete") == include_default
        assert (record["status"] == "completed") == include_default
        if not include_default:
            assert "default" in receipt["detail"] and not results[4]["result"]["recorded"]
        await manager.close()

    asyncio.run(scenario())


def test_goal_receipt_does_not_transfer_to_revised_request(settings, skills):
    from agent_harness.delivery import Delivery
    from agent_harness.runtime.tools import ToolRegistry
    from agent_harness.store import Store
    settings.execution.approval_mode = "trusted"
    root = settings.workspace
    (root / "item.py").write_text(ORIGINAL)
    store = Store(settings.state_dir / "goals.sqlite3")
    entry = Delivery(settings, store, "checkpoint", root, "local")
    tools = ToolRegistry(settings, skills)
    entry.register(tools)
    request = ["Add an option in item.py."]
    entry.bind_request(request, True)
    (root / "item.py").write_text(PRODUCT)
    (root / "test_item.py").write_text(CASES + PROTECTED)
    result = asyncio.run(tools.call("verify_goal_project", {}))
    assert result["receipt"]["status"] == "passed" and entry.completion()[0]
    resumed = Delivery(settings, store, "checkpoint", root, "local")
    resumed.register(ToolRegistry(settings, skills))
    resumed.bind_request([*request, "Also preserve the old behavior on negative values."], False)
    assert entry.baseline == resumed.baseline and not resumed.completion()[0]


@pytest.mark.parametrize("instructions", [
    ["Fix old.py.", "Use item.py instead."],
    ["Fix item.py, leave old.py unchanged."],
    ["请修改 item.py，保留 old.py 原状。"],
    ["Read old.py then update item.py."],
])
def test_goal_checks_only_current_edit_targets_across_restarts(settings, skills, instructions):
    root = settings.workspace
    for name in ("item.py", "old.py"):
        (root / name).write_text(ORIGINAL.replace("value):", "value, trace=False):"))
    goal, tools = attach(settings, skills, "local")
    goal.bind_request(instructions[:1], True)
    (root / "test_item.py").write_text(CASES)
    resumed, registry = attach(settings, skills, "local")
    resumed.bind_request(instructions, False)
    assert resumed.baseline_options["item.py"] == {"render": ["trace"]}
    assert "item.py" in resumed.coverage([], 1, True)
    (root / "item.py").write_text(PRODUCT.replace("value, double", "value, trace=False, double"))
    receipt = call(registry, "verify_goal_project")["receipt"]
    assert receipt["exit_code"] == 0 and receipt["status"] == "failed"
    assert "default" in receipt["detail"] and "double" in receipt["detail"]
    (root / "test_item.py").write_text(CASES + PROTECTED)
    assert call(registry, "verify_goal_project")["ok"] and resumed.completion()[0]


def test_goal_correction_rechecks_verification_without_resending_uncertain_deployment(settings, skills, release):
    configure(settings, release)
    goal, tools = attach(settings, skills)
    goal.bind_request(["Review the project."], True)
    assert call(tools, "verify_goal_project")["ok"]
    target = release[1]
    (target / "lost-ack").touch()
    grant(tools)
    assert not call(tools, "deploy_goal_project")["ok"]
    resumed, registry = attach(settings, skills)
    resumed.bind_request(["Review the project.", "Include the new requirements."], False)
    assert resumed.summary()["next_step"] == "check_goal_health"
    assert call(registry, "check_goal_health")["ok"]
    assert resumed.summary()["next_step"] == "verify_goal_project"
    assert call(registry, "verify_goal_project")["ok"]
    assert call(registry, "deploy_goal_project")["reused"]
    assert resumed.completion()[0]
    assert len((target / "submissions").read_text().splitlines()) == 1


def test_test_only_goal_refuses_product_write_and_runs_real_tests(settings, skills):
    settings.execution.approval_mode = "trusted"
    (settings.workspace / "item.py").write_bytes(PRODUCT.encode())
    actions = [
        tool("write_file", path="item.py", content="pass", expected_sha256=hashlib.sha256(PRODUCT.encode()).hexdigest()),
        tool("write_file", path="test_item.py", content=CASES + PROTECTED),
        tool("verify_goal_project"),
        tool("update_goal", status="complete", reason="The requested tests passed with the original source."),
    ]

    async def reply(messages, names, config):
        return actions.pop(0) if actions else tool("update_goal", status="blocked", reason="Inspect test receipt.")

    async def scenario():
        manager = make_manager(settings, skills, reply)
        sid = manager.create_session()["id"]
        rid = (await manager.goals.handle(sid, "/goal --local Write tests only for item.py."))["run_id"]
        await manager.tasks[rid]
        report = manager.run(rid)
        assert (settings.workspace / "item.py").read_bytes() == PRODUCT.encode()
        results = [e["data"] for e in report["events"] if e["type"] == "tool_result"]
        assert not results[0]["ok"] and "test-only" in results[0]["error"]["message"].lower()
        assert report["status"] == "completed", json.dumps(results)[:2000]
        await manager.close()

    asyncio.run(scenario())


def test_goal_rejects_unobserved_completion_in_chat_and_store(settings, skills):
    settings.execution.max_steps = 1

    async def reply(messages, names, config):
        return {"role": "assistant", "content": "All checks passed. Delivered successfully."}

    async def scenario():
        manager = make_manager(settings, skills, reply)
        sid = manager.create_session()["id"]
        rid = (await manager.goals.handle(sid, "/goal --local Check the release."))["run_id"]
        await manager.tasks[rid]
        assert manager.goals.get(sid)["status"] == "blocked"
        for source in [manager.run(rid)["events"], manager.session(sid)["messages"]]:
            assert "Delivered successfully" not in json.dumps(source)
        await manager.close()

    asyncio.run(scenario())
