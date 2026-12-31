"""Native tool packets and actual workspace receipts during bounded report correction."""
import asyncio
import json
import sys
import time

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.runtime.manager import RunManager
from agent_harness.runtime.model import ModelClient
from agent_harness.runtime.progress import Progress
from agent_harness.store import Store
from agent_harness.tests.test_model import response


def test_repeated_diffs_and_different_argument_values_cannot_extend_a_stalled_task():
    progress = Progress("Review the changes.", [])
    progress.started = time.monotonic() - 301
    for path in ("one.py", "two.py", "three.py"):
        progress.observe("read_diff", {}, {"ok": True, "result": {"path": path, "sha256": path, "diff": "+enabled"}})
        assert progress.stale == 0 and path in progress.last
    for i in range(3):
        progress.observe("read_diff", {}, {"ok": True, "result": {
            "path": path, "sha256": path, "diff": "+enabled", "change_id": str(i)}})
    assert progress.stale == 3
    for code in ("task_outcome_unverified", "invalid_tool_arguments"):
        progress.observe("report_task_outcome", {}, {"ok": False, "error": {"code": code, "message": code}})
        assert not progress.exhausted()
    for i in range(12):
        progress.observe("report_task_outcome", {"evidence": [None] * i}, {"ok": False, "error": {
            "code": "invalid_tool_arguments", "message": f"Invalid item {i}."}})
        if progress.exhausted():
            break
    assert progress.exhausted() and i < 8


@pytest.mark.parametrize("repair", [True, False])
def test_real_diffs_overlong_report_and_bounded_revision(settings, skills, repair, monkeypatch):
    # Exercise the tighter inactivity bound used after a long run without waiting five minutes.
    init = Progress.__init__

    def long_running(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.started -= 301

    monkeypatch.setattr(Progress, "__init__", long_running)
    settings.execution.approval_mode = "trusted"
    settings.execution.max_context_chars = 36000
    settings.execution.max_steps = 30
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", model="offline-script", tool_mode="native")
    modules = ("red", "green", "blue")
    (settings.workspace / "test_palette.py").write_text(
        "import unittest, red, green, blue\nclass TestPalette(unittest.TestCase):\n"
        "    def test_values(self): self.assertEqual((red.level, green.level, blue.level), (1, 2, 3))\n")
    task = "Implement color settings in red.py, green.py and blue.py. Run the regression tests."
    actions = [("report_task_outcome", {"status": "working", "goal": task,
                "criteria": ["Modify the three source files.", "Run the regression tests."]})]
    actions.extend(("write_file", {"path": f"{module}.py", "content": f"level = {i}\n"})
                   for i, module in enumerate(modules, 1))
    actions.append(("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", "test_palette.py"]}))
    actions.extend(("read_diff", {"path": f"{m}.py"}) for m in modules)
    limits, changes, diffs, feedback, compact = [], {}, [], [], []
    command = None

    def handle(request):
        nonlocal command
        body = json.loads(request.content)
        last = body["messages"][-1]
        if body["messages"][0]["content"].startswith("Prepare an Agentlab history handoff"):
            return httpx.Response(200, json=response('{"handoff":"Review the recorded palette."}'))
        schema = next(t["function"] for t in body["tools"] if t["function"]["name"] == "report_task_outcome")
        compact.append("description" not in schema)
        limits.append(schema["parameters"]["properties"]["evidence"].get("maxItems"))
        if last["role"] == "tool":
            payload = json.loads(last["content"])
            result = payload.get("result", {})
            if not payload["ok"]:
                feedback.append(payload["error"])
            elif "bytes_written" in result:
                changes[result["path"]] = result["change_id"]
            elif "diff" in result:
                diffs.append(payload["receipt"])
            elif result.get("exit_code") == 0:
                command = payload["receipt"]
            elif result.get("status") == "completed":
                return httpx.Response(200, json=response("The three settings are in place. 1 test passed."))
        if actions:
            name, args = actions.pop(0)
            if name == "read_diff":
                args["change_id"] = changes[args["path"]]
        else:
            name = "report_task_outcome"
            size = 11 if not feedback else 13 if len(feedback) == 1 or not repair else 4
            rows = [{"criterion": 1, "receipt": diffs[i % 3], "observation": "Modified a color setting."}
                    for i in range(size - 1)]
            rows.append({"criterion": 2, "receipt": command if feedback else diffs[0],
                         "observation": "The regression test passed."})
            args = {"status": "completed", "evidence": rows}
        call = {"id": f"action{len(limits)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}
        return httpx.Response(200, json=response(None, [call]))

    async def scenario():
        manager = RunManager(settings, Store(settings.state_dir / "runs.sqlite3"), skills,
                             lambda config: ModelClient(config, httpx.MockTransport(handle)))
        try:
            rid = manager.start(manager.create_session()["id"], task)
            await manager.tasks[rid]
            return manager.run(rid)
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert len(set(diffs)) == 3 and command, (changes, feedback, run.get("error"))
    assert feedback and "Criterion 2" in feedback[0]["message"] and "passing test" in feedback[0]["message"], (feedback, run.get("error"))
    assert feedback[1]["code"] == "invalid_tool_arguments"
    assert all(token in feedback[1]["message"] for token in ("evidence", "13", "12"))
    assert all(compact) and set(limits) == {12}
    results = [e["data"] for e in run["events"] if e["type"] == "tool_result"]
    assert [e["progress"]["repeats"] for e in results if e["name"] == "read_diff"] == [0, 0, 0]
    assert sum(e["name"] == "run_command" for e in results) == 1
    assert not any(e["type"] == "approval_required" for e in run["events"])
    assert len(limits) < settings.execution.max_steps
    outcomes = [e["data"] for e in run["events"] if e["type"] == "task_outcome" and e["data"]["status"] == "completed"]
    if repair:
        assert len(feedback) == 2 and run["status"] == "completed", (feedback, run.get("error"))
        assert len(outcomes) == 1 and len(outcomes[0]["evidence"]) == 4
    else:
        assert not outcomes and run["status"] == "blocked", run.get("error")
        assert 2 < len(feedback) <= 6
        assert "12" in run["error"]["message"]
