"""Scripted corrections with real dispatch boundaries, no live model or remote actions."""
import asyncio
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.runtime.compaction import WorkingContext
from agent_harness.runtime.model import ModelClient
from agent_harness.store import Store
from agent_harness.tests.test_agent_teams import manager_for
from agent_harness.tests.test_context_compaction import events, old_history
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_model import quiet, response


@pytest.mark.parametrize("mode", ["native", "json"])
def test_read_correction_reaches_model_without_reflecting_rejected_payload(settings, skills, mode):
    settings.models["demo"] = ModelConfig(endpoint="https://fixture.invalid", tool_mode=mode)
    (settings.workspace / "sheet.txt").write_text("The count is 41.")
    packets = []

    def handle(request):
        packets.append(json.loads(request.content)["messages"])
        if len(packets) <= 2:
            args = {"PRIVATE-key": "PRIVATE-value", "start_line": "PRIVATE"} if len(packets) == 1 else {"path": "sheet.txt"}
            message = (response(json.dumps(dict(action="tool", name="read_file", arguments=args)))
                       if mode == "json" else response(None, tool("read_file", **args)["tool_calls"]))
        else:
            text = "The count is 41."
            message = response(json.dumps(dict(action="final", content=text)) if mode == "json" else text)
        return httpx.Response(200, json=message)

    async def scenario():
        manager = manager_for(settings, skills, lambda c: ModelClient(c, httpx.MockTransport(handle)))
        try:
            sid = manager.create_session()["id"]
            rid = manager.start(sid, "Read sheet.txt and tell me the count.")
            await manager.tasks[rid]
            return manager.store.run(rid), manager.store.session(sid)["messages"]
        finally:
            await manager.close()

    run, original = asyncio.run(scenario())
    assert run["status"] == "completed" and len(packets) == 3, run["error"]
    assert "PRIVATE" not in json.dumps(packets) and "PRIVATE-key" in json.dumps(original)
    error = json.loads(packets[1][-1]["content"].removeprefix("TOOL_RESULT "))["error"]
    assert error["code"] == "invalid_tool_arguments"
    assert all(word in error["message"] for word in ("path", "start_line", "integer"))
    assert "Missing path" not in packets[2][0]["content"]
    assert "41" in original[-1]["content"]
    assert [row["name"] for row in events(run, "tool_started")] == ["read_file"]


@pytest.mark.parametrize("goal, approve", [(False, True), (False, False), (True, True), (True, False)])
def test_no_write_until_corrected_and_separately_approved(settings, skills, goal, approve):
    packets = []
    path = settings.workspace / "card.txt"

    async def reply(messages, names, config):
        packets.append(messages)
        if len(packets) == 1:
            return tool("write_file", content="PRIVATE-content")
        if len(packets) == 2:
            return tool("write_file", path="card.txt", content="teal")
        if len(packets) == 3:
            return tool("read_file", path="routing.txt")
        question = "Which reviewer should I use for the card?"
        return {"role": "assistant", "content": question} if goal else tool("ask_user", question=question)

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="all")["id"]
            prompt = "Create card.txt containing teal. Find the reviewer in routing.txt or ask me if it is missing."
            rid = ((await manager.goals.handle(sid, "/goal --local " + prompt))["run_id"] if goal
                   else manager.start(sid, prompt))
            task = manager.tasks[rid]
            async with asyncio.timeout(45):
                while not task.done():
                    pending = manager.approvals.get(rid)
                    if pending and not pending.future.done():
                        assert not path.exists() and len(packets) == 2
                        manager.decide(rid, pending.id, approve)
                    await asyncio.wait({task}, timeout=0.05)
            if goal and approve:
                assert manager.goals.get(sid)["status"] == "paused"
            return manager.store.run(rid)
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert len(packets) >= 2 and "PRIVATE" not in json.dumps(packets), run["error"]
    assert "Missing path" in packets[1][-1]["content"]
    reviews = events(run, "approval_required")
    assert len(reviews) == 1 and reviews[0]["arguments"]["path"] == "card.txt", run["error"]
    started = [row["name"] for row in events(run, "tool_started")]
    # Ordinary recovery also checks the directory once for a missing file.
    assert started == (["write_file", "read_file"] + ([] if goal else ["list_files"]) if approve else [])
    if approve:
        assert path.read_text() == "teal" and run["status"] == "needs_input", run["error"]
        assert "reviewer" in events(run, "needs_input")[0]["message"]
        if not goal:
            assert "reviewer" in events(run, "input_requested")[0]["question"]
    else:
        assert not path.exists() and run["error"]["code"] == "approval_denied" and len(packets) == 2


def test_identical_rejected_proposal_stops_without_dispatch(settings, skills):
    settings.execution.max_steps = 14
    async def reply(*_):
        return tool("write_file", path="PRIVATE", extra="PRIVATE")

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="all")["id"]
            rid = manager.start(sid, "Write a brief note.")
            await manager.tasks[rid]
            return manager.store.run(rid)
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert run["status"] == "blocked" and "PRIVATE" not in json.dumps(run), run["error"]
    assert 1 < len(events(run, "tool_result")) < 14
    assert not events(run, "tool_started") and not events(run, "approval_required")


def test_malformed_question_defers_sibling_and_preserves_human_decision(settings, skills):
    packets = []
    async def reply(messages, names, config):
        packets.append(messages)
        if len(packets) == 1:
            batch = tool("write_file", path="pending.txt", content="unapproved")
            batch["tool_calls"] += tool("ask_user", detail="PRIVATE")["tool_calls"]
            return batch
        return tool("ask_user", question="Which material should be used?", options=["Glass", "Steel"])

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = manager.start(sid, "Ask me to choose the material before recording it.")
            await manager.tasks[rid]
            return manager.store.run(rid)
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert run["status"] == "needs_input" and len(packets) == 2, run.get("error")
    assert "PRIVATE" not in json.dumps(packets) and "Missing question" in packets[1][-1]["content"]
    assert events(run, "input_requested")[0]["options"] == ["Glass", "Steel"]
    assert not events(run, "tool_started") and not (settings.workspace / "pending.txt").exists()


@pytest.mark.parametrize("mode", ["native", "json"])
def test_handoff_guess_cannot_replace_current_process_receipts(settings, mode):
    config = ModelConfig(endpoint="https://fixture.invalid", tool_mode=mode)
    settings.execution.max_context_chars = 6500
    packets = []
    guess = "Outcome unknown. A transient outage may explain it."

    def handle(request):
        packets.append(json.loads(request.content)["messages"])
        content = json.dumps({"handoff": guess}) if len(packets) == 1 else "Observed two unsuccessful checks."
        return httpx.Response(200, json=response(content))

    store = Store(settings.state_dir / "runs.sqlite3")
    session = store.create_session()["id"]
    calls = [tool("run_command", argv=["local-check", str(n)])["tool_calls"][0] for n in range(2)]
    messages = [*old_history(), {"role": "user", "content": "Check the two local records."},
                {"role": "assistant", "tool_calls": calls, "content": None}]
    for n, call in enumerate(calls):
        result = {"ok": False, "exit_code": 1, "attempt_id": f"attempt-{n}", "stderr": "Invalid value. " * 1300}
        messages.append({"role": "tool", "tool_call_id": call["id"],
                         "content": json.dumps({"ok": True, "result": result})})

    async def scenario():
        client = ModelClient(config, httpx.MockTransport(handle))
        context = WorkingContext(store, session, messages, config, settings.execution, client, settings.root)
        view = await context.prepare(messages, "Check the records.", [], quiet)
        assert view.characters <= 6500 and view.projected_results == 2
        await client.complete(view.wire, [], quiet, tools=False)

    asyncio.run(scenario())
    assert len(packets) == 2 and guess in json.dumps(packets[-1])
    guidance = packets[-1][0]["content"]
    assert all(word in guidance for word in ("history", "replay", "result.ok", "exit_code", "hypotheses", "new evidence"))
    for record in packets[-1][-2:]:
        data = json.loads(record["content"].removeprefix("TOOL_RESULT "))
        assert data["ok"] is True and data["result"]["ok"] is False and data["result"]["exit_code"] == 1
    assert "Invalid value." in messages[-1]["content"]
