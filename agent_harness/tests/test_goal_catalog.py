"""Exercise the native tool view without granting new operations or changing the active role."""
import asyncio
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.errors import HarnessError
from agent_harness.runtime.context import GoalToolCatalog
from agent_harness.runtime.model import ModelClient
from agent_harness.runtime.tools import ToolRegistry
from agent_harness.tests.test_agent_teams import manager_for
from agent_harness.tests.test_context_compaction import request_chars
from agent_harness.tests.test_model import response


BUDGET = 58000
GENERAL = {"id": "general", "builtin": True}


def contracts(schemas):
    return {row["function"]["name"]: row["function"] for row in schemas}


def test_catalog_is_an_intersection_of_current_public_tools(settings, skills):
    tools = ToolRegistry(settings, skills)
    small = tools.schemas()
    assert not GoalToolCatalog.attach(tools, small, BUDGET, "native", GENERAL, "local")
    for n in range(24):
        entry = tools.add_runtime_tool(f"measure_{n}", "Measure. " * 100, {"private": {"type": "string"}}, [], None)
        entry["model_schema"] = {"type": "object", "properties": {"quantity": {"type": "integer"}}}
    large = tools.schemas()
    for mode, role, scope, budget in [
        ("json", GENERAL, "local", BUDGET), ("disabled", GENERAL, "local", BUDGET),
        ("native", GENERAL, "delivery", BUDGET), ("native", GENERAL, None, BUDGET),
        ("native", {"id": "coding", "builtin": True}, "local", BUDGET),
        ("native", {"id": "general", "builtin": False}, "local", BUDGET),
        ("native", GENERAL, "local", 13500), ("native", GENERAL, "local", 500000),
    ]:
        assert GoalToolCatalog.attach(tools, large, budget, mode, role, scope) is None
        assert "load_tool" not in tools.entries
    large_budget = len(json.dumps(large)) * 7
    assert not GoalToolCatalog.attach(tools, large, large_budget, "native", GENERAL, "local")
    catalog = GoalToolCatalog.attach(tools, large, large_budget, "native", GENERAL, "local", large_budget * .8)
    assert catalog is GoalToolCatalog.attach(tools, large, large_budget, "native", GENERAL, "local")
    assert catalog is GoalToolCatalog.attach(tools, tools.schemas(), BUDGET, "native", GENERAL, "local")
    view = contracts(catalog.project(tools.schemas(), BUDGET))
    assert "load_tool" in view and "measure_1" not in view
    assert all(name in view or name in catalog.guidance.splitlines()[-1].split(", ") for name in contracts(large))
    assert "newest first" in view["load_tool"]["description"]
    for n in range(5):
        ack = asyncio.run(tools.call("load_tool", {"tool_name": f"measure_{n}"}))
        assert ack["status"] == "definition_requested" and "up to three" in ack["detail"]
    view = contracts(catalog.project(tools.schemas(), BUDGET))
    assert [n for n in view if n.startswith("measure_")] == ["measure_2", "measure_3", "measure_4"]
    assert "measure_0" in catalog.guidance
    asyncio.run(tools.call("load_tool", {"tool_name": "measure_0"}))
    view = contracts(catalog.project(tools.schemas(), BUDGET))
    assert "measure_0" in view and "measure_2" not in view
    assert view["measure_4"] == contracts(large)["measure_4"] and "private" not in json.dumps(view)
    active = [row for row in tools.schemas() if row["function"]["name"] != "measure_4"]
    assert "measure_4" not in contracts(catalog.project(active, BUDGET))
    assert "measure_4" not in catalog.guidance
    for name in ("measure_4", "revoked_name", "load_tool"):
        with pytest.raises(HarnessError) as err:
            asyncio.run(tools.call("load_tool", {"tool_name": name}))
        assert err.value.code == "invalid_tool_arguments" and name not in str(err.value)
    with pytest.raises(HarnessError):
        tools.validate("load_tool", {"tool_name": "measure_2", "arguments": {"quantity": 5}})


@pytest.mark.parametrize("approve", [False, True])
def test_load_tool_survives_handoff_and_round_boundary_but_does_not_grant_execution(settings, skills, approve):
    limit = 120000 if approve else BUDGET
    settings.execution.max_context_chars = limit
    settings.execution.max_steps = 2
    settings.execution.goal_retry_delay = .01
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", tool_mode="native")
    (settings.workspace / "parcel.py").write_text("print('parcel weight 14')\n")
    (settings.workspace / "test_mass.py").write_text(
        "import unittest\nclass Mass(unittest.TestCase):\n    def test_weight(self): self.assertEqual(7 * 2, 14)\n")
    batch_count = 4 if approve else 2
    for i in range(batch_count):
        (settings.workspace / f"batch{i}.txt").write_text("shipping label " * 1800)
    steps = [
        [("read_file", {"path": f"batch{i}.txt"}) for i in range(batch_count)] + [
            ("load_tool", {"tool_name": "run_python_script"})],
        [("run_python_script", {"args": []})],
        [("run_python_script", {"path": "parcel.py", "request_review": True})],
        [("verify_goal_project", {"test_files": ["test_mass.py"]})],
        [("update_goal", {"status": "complete", "reason": "Checked the weight.", "result": "14"})],
    ]
    requests = []

    def handle(request):
        body = json.loads(request.content)
        assert request_chars(body) <= limit
        if "tools" not in body:
            return httpx.Response(200, json=response('{"handoff":"Package weight is unknown."}'))
        i = len(requests)
        requests.append(body)
        calls = [{"type": "function", "id": f"box-{i}-{j}", "function": {"name": name,
                  "arguments": json.dumps(args)}} for j, (name, args) in enumerate(steps[i])]
        return httpx.Response(200, json=response(None, calls))

    async def scenario():
        manager = manager_for(settings, skills, lambda c: ModelClient(c, httpx.MockTransport(handle)))
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = (await manager.goals.handle(sid, "/goal --local Inspect the labels and report the package weight."))["run_id"]
            while not manager.tasks[rid].done():
                pending = manager.approvals.get(rid)
                if pending and not pending.future.done():
                    assert len(requests) == 3
                    manager.decide(rid, pending.id, approve)
                await asyncio.sleep(.02)
            return manager.store.run(rid)
        finally:
            await manager.close()

    run = asyncio.run(asyncio.wait_for(scenario(), 60))
    events = lambda kind: [e["data"] for e in run["events"] if e["type"] == kind]
    first = contracts(requests[0]["tools"])
    initial = events("context_prepared")[0]
    assert set(initial["offered_tool_names"]) == set(first)
    assert "run_python_script" not in first and "load_tool" in first
    system = requests[0]["messages"][0]["content"]
    assert all(n in first or n in system for n in initial["tool_names"])
    assert first["update_goal"]["parameters"]["properties"]["result"]["maxLength"] == 2000
    assert first["verify_goal_project"]["parameters"]["properties"]["test_files"]["maxItems"] == 8
    assert "expected_sha256" in first["edit_file"]["parameters"]["required"]
    assert first["run_command"]["parameters"]["properties"]["argv"]["minItems"] == 1
    assert events("context_compacted") and len(events("goal_round")) >= 2
    for body in requests[1:3]:
        contract = contracts(body["tools"])["run_python_script"]
        assert contract["parameters"]["required"] == ["path"]
        assert contract["parameters"]["properties"]["request_review"]["type"] == "boolean"
        assert contract["description"] and "Current goal data (JSON)" in body["messages"][0]["content"]
    assert "Missing path" in json.dumps(requests[2]["messages"])
    assert [e["name"] for e in events("approval_required")] == ["run_python_script"]
    started = [e["name"] for e in events("tool_started")]
    assert started.count("run_python_script") == int(approve)
    if approve:
        assert run["status"] == "completed" and events("assistant")[-1]["content"] == "14"
        assert started.count("verify_goal_project") == 1
    else:
        assert run["error"]["code"] == "approval_denied" and not events("assistant")
        assert "verify_goal_project" not in started
