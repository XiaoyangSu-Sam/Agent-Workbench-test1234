"""Long-task replay without network access. Persist the question to the real store."""
import asyncio
import json

import pytest

from agent_harness.config import ModelConfig
from agent_harness.errors import HarnessError
from agent_harness.runtime.manager import RunManager
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.runtime.task_scope import TaskScope
from agent_harness.store import Store
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_task_recovery import run_chat


@pytest.mark.parametrize("mode", ["native", "json"])
@pytest.mark.parametrize("summary", [True, False])
def test_correction_after_32_exchanges(settings, skills, mode, summary):
    root = settings.workspace
    for path in ["BASE-A", "DEV-BLUE-73", "DEV-RED-15"]:
        (root / path).mkdir()
        (root / path / "state.txt").write_text(path)
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", tool_mode=mode)
    settings.execution.max_context_chars = 62000
    store = Store(settings.state_dir / "runs.sqlite3")
    seen = []

    class Model:
        def __init__(self, config):
            pass

        async def summarize(self, messages, tokens):
            if not summary:
                raise TimeoutError()
            return {"content": json.dumps({"handoff": "Old background only."})}

        async def complete(self, messages, schemas, emit, tools=True):
            seen.append(messages)
            current = "DEV-RED-15" if len(seen) > 2 else "DEV-BLUE-73"
            if len(seen) % 2:
                args = {"path": current + "/state.txt"}
                if mode == "native":
                    return tool("read_file", **args)
                content = json.dumps({"action": "tool", "name": "read_file", "arguments": args})
            else:
                content = current if mode == "native" else json.dumps({"action":"final","content":current})
            return {"role":"assistant","content":content}

    async def check():
        manager = RunManager(settings, store, skills, Model)
        try:
            sid = manager.create_session()["id"]
            history = [{"role":"user","content":"Protect BASE-A."},
                       {"role":"assistant","content":"History " * 6000},
                       {"role":"user","content":"Run all further checks only on DEV-BLUE-73."}]
            for i in range(32):
                history.extend([{"role":"assistant","content":"Background " * 500},
                                {"role":"user","content":f"Routine exchange {i}"}])
            store.save_messages(sid, history + [{"role":"assistant","content":"Ready."}])
            for target, prompt in [("DEV-BLUE-73", "Continue."), ("DEV-RED-15", "Switch to DEV-RED-15.")]:
                rid = manager.start(sid, prompt)
                await manager.tasks[rid]
                result = manager.run(rid)
                assert result["status"] == "completed", result["error"]
                assert "Protect BASE-A" in seen[-1][0]["content"]
                assert "Current target only: " + target in seen[-1][0]["content"]
                assert [e["data"]["result"]["path"] for e in result["events"] if e["type"] == "tool_result"] == [
                    target + "/state.txt"]
                if target == "DEV-BLUE-73":
                    methods = [e["data"]["summary_method"] for e in result["events"] if e["type"] == "context_compacted"]
                    assert ("model" if summary else "extractive") in methods
        finally:
            await manager.close()
    asyncio.run(check())


def test_scope_rejects_stale_actions(settings):
    scope = TaskScope([], ["Protect BASE-A.", "Run all further checks only on DEV-BLUE-73.",
                           "Switch to DEV-RED-15."], settings.workspace)
    for target in ("BASE-A", "DEV-BLUE-73", "unknown"):
        with pytest.raises(HarnessError, match="target"):
            scope.validate("read_file", {"path": target + "/a"}, "read")
        with pytest.raises(HarnessError, match="target"):
            scope.validate("run_command", {"argv": ["python", "check.py", target]}, "execute")
    assert not TaskScope([{"role":"user","content":"Protect BASE-A."}],
                         ["New task. Continue."], settings.workspace).guidance()


def test_pending_restart_and_old_reference(settings, skills):
    settings.execution.max_steps = 60
    settings.execution.max_context_chars = 54000
    root = settings.workspace
    for path in ("DEV-A", "DEV-B"):
        (root / path).mkdir()
        (root / path / "result.txt").write_text(path)
    (root / "spec.md").write_text("Shared spec v1")
    (root / "log.txt").write_text(("routine " * 600 + "\n") * 32)
    seen = []
    actions = iter([tool("read_file", path="spec.md"),
        tool("report_task_outcome",status="working",goal="Inspect the selected result.",
             criteria=["Read the current result."],assumptions=["The candidate is ready."]),
        tool("read_file", path="DEV-A/result.txt"),
        *(tool("read_file",path="log.txt",start_line=i,end_line=i) for i in range(1,33)),
        tool("ask_user",question="Which build should I verify?"),
        tool("read_file",path="DEV-B/result.txt"), {"role":"assistant","content":"DEV-B"},
        {"role":"assistant","content":"Fresh."}])

    async def reply(messages, names, config):
        seen.append(messages[0]["content"])
        return next(actions)

    async def check():
        manager = make_manager(settings, skills, reply)
        sid = manager.create_session()["id"]
        first = manager.start(sid, "Inspect spec.md and log.txt and the candidate. Target DEV-A.")
        await manager.tasks[first]
        result = manager.run(first)
        assert result["status"] == "needs_input", result["error"]
        assert any(e["type"] == "context_compacted" for e in result["events"])
        await manager.close()
        manager = make_manager(settings, skills, reply)
        try:
            pending = manager.pending_input(manager.store.session(sid))
            stored = pending["task_outcome"]
            assert stored["receipts"][0]["target"] == "spec.md"
            old = stored["receipts"][1]["receipt"]
            restored = TaskOutcome(stored)
            restored.bind(TaskScope([], [pending["objective"], "Switch to DEV-B."], root))
            restored.report("working",goal="Read the new build",criteria=["Read the current result."])
            with pytest.raises(HarnessError, match="correction"):
                restored.report("completed",evidence=[{"criterion":1,"receipt":old,"observation":"OK"}])
            second = manager.start(sid, "Switch to DEV-B.", answer_to=first)
            await manager.tasks[second]
            assert manager.run(second)["status"] == "completed", manager.run(second)["error"]
            assert "spec.md" in seen[-1] and "Unconfirmed assumptions" in seen[-1]
            with pytest.raises(HarnessError):
                manager.start(sid, "Switch to DEV-B.", answer_to=first)
            third = manager.start(sid, "New task. Say Fresh.")
            await manager.tasks[third]
            assert "spec.md" not in seen[-1] and "Unconfirmed assumptions" not in seen[-1]
            assert len(seen) == 39
        finally:
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize("mode", ["native","json"])
def test_budget_floor_and_skill_reference(settings, skills, mode):
    folder = settings.root / "skills/local-coding/references"
    folder.mkdir()
    (folder / "gate.txt").write_text("Return code ECHO-71.")
    (folder / "unused.txt").write_text("Unrelated material.")
    skills.refresh()
    def from_resource(messages):
        result = json.loads(messages[-1]["content"].removeprefix("TOOL_RESULT "))["result"]
        return result["content"].split()[-1].rstrip(".")
    result, reply, calls = run_chat(settings, skills, "/skill local-coding Find the gate code.", [
        ("read_skill_resource", {"skill_id":"local-coding","path":"references/gate.txt"}), from_resource], mode=mode)
    assert "references/gate.txt" in calls[0] and "Unrelated material." not in calls[0] and "ECHO-71" not in calls[0]
    assert reply == "ECHO-71" and result["status"] == "completed"
    parts = next(e["data"]["budget_breakdown"] for e in result["events"] if e["type"] == "context_usage")
    assert parts["mode"] == mode and min(parts[k] for k in parts if k != "mode") > 0
    settings.execution.max_context_chars = 4000
    result, _, calls = run_chat(settings, skills, "Protect BASE-A. " + "Required instruction. " * 250,
                               [("write_file",{"path":"bad.txt","content":"bad"})], mode=mode)
    assert result["error"]["code"] == "context_limit" and not calls and not (settings.workspace / "bad.txt").exists()


def test_no_progress_and_final_budget_exit(settings, skills):
    plan = ("report_task_outcome", {"status":"working","goal":"Check the result.","criteria":["Read the current result."]})
    result, reply, calls = run_chat(settings, skills, "Check the result.", [plan])
    assert result["status"] == "blocked" and len(calls) <= 5 and "No new evidence" in reply
    settings.execution.max_steps = 1
    result, reply, _ = run_chat(settings, skills, "Modify the app so users see an alert.", [
        ("write_file",{"path":"app.py","content":"print('ready')"})])
    assert result["status"] == "blocked" and not (settings.workspace / "app.py").exists()
    assert "plan_feature" in reply


def test_restricted_resources_and_stale_dispatch(settings, skills):
    from agent_harness.runtime.context import system_prompt
    selected = {"id":"private-example","instructions":"Use the reference.","resources":["references/hidden.md"]}
    assert "hidden.md" not in system_prompt(skills, "native", tool_names=["read_file"], selected_skills=[selected])
    for target in ("BASE-A","DEV-BLUE"):
        (settings.workspace / target).mkdir()
        (settings.workspace / target / "note.txt").write_text(target)
    result, reply, _ = run_chat(settings, skills, "Protect BASE-A. Run all further checks only on DEV-BLUE.", [
        ("read_file",{"path":"BASE-A/note.txt"}),"Done."])
    assert result["status"] == "blocked" and "protected" in reply
    assert not any(e["type"]=="tool_started" for e in result["events"])


def test_repeated_reports_cannot_silently_drop_a_condition():
    outcome = TaskOutcome()
    outcome.report("working", goal="Compare", criteria=["Inspect both", "Keep original"])
    with pytest.raises(HarnessError,match="drop"):
        outcome.report("working", goal="Compare", criteria=["Inspect both"])
