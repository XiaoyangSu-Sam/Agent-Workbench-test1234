"""Inspect actual model packets at a bounded local Goal's round boundary."""
import asyncio
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.runtime.compaction import WorkingContext, tool_preview
from agent_harness.runtime.model import ModelClient
from agent_harness.store import Store
from agent_harness.tests.test_agent_teams import manager_for
from agent_harness.tests.test_context_compaction import events, request_chars
from agent_harness.tests.test_model import quiet, response


def test_next_decision_receives_each_fitting_source_including_round_end(settings, skills, tmp_path):
    settings.execution.max_context_chars = 32000
    settings.execution.max_steps = 4
    settings.execution.goal_retry_delay = .01
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", tool_mode="native")
    objective = "Inspect the station calibration modules in sequence. Keep every file unchanged and report the offset."
    sources = {}
    for i in range(8):
        label = "湿度校准值" if i % 4 == 3 else "reading"
        rows = [f"    {n}: ({i + n}, {n * 2}),  # {label} {n}" for n in range(84 if i % 4 == 3 else 61)]
        source = "COEFFICIENTS = {\n" + "\n".join(rows) + f"\n}}\nOFFSET = {i}"
        path = f"sensor_{i}.py"
        (settings.workspace / path).write_text(source, encoding="utf-8")
        sources[path] = source
    (settings.workspace / "test_station.py").write_text(
        "import unittest\nfrom sensor_7 import OFFSET\nclass Calibration(unittest.TestCase):\n"
        "    def test_offset(self): self.assertEqual(OFFSET, 7)\n")

    queued = list(sources)
    reads, decisions, summaries, missed = [], [], [], []
    verified = False

    def handle(request):
        nonlocal verified
        body = json.loads(request.content)
        messages = body["messages"]
        size = request_chars(body)
        assert size <= 32000
        if "tools" not in body:
            summaries.append({"before_decision": len(decisions) + 1, "characters": size})
            return httpx.Response(200, json=response('{"handoff":"Earlier calibration records were inspected."}'))
        system = messages[0]["content"]
        state = json.JSONDecoder().raw_decode(system.split("Current goal data (JSON)\n")[1])[0]
        assert state["objective"] == objective
        assert {"read_file", "verify_goal_project", "update_goal", "load_tool"} <= {
            row["function"]["name"] for row in body["tools"]}
        step = {"round": state["rounds"], "characters": size}
        decisions.append(step)
        if reads and not verified:
            call_id, path = reads[-1]
            records = [json.loads(m["content"]) for m in messages if m.get("tool_call_id") == call_id]
            complete = len(records) == 1 and records[0].get("result", {}).get("content") == sources[path]
            step.update(previous=path, source_chars=len(sources[path]), complete=complete)
            if not complete and path not in missed:
                missed.append(path)
                queued.insert(0, path)  # A decision without the requested body asks for it once more.
        call_id = f"calibration-{len(decisions)}"
        if queued:
            path = queued.pop(0)
            name, args = "read_file", {"path": path}
            reads.append((call_id, path))
        elif not verified:
            name, args = "verify_goal_project", {}
            verified = True
        else:
            assert state["delivery"]["ready"]
            name, args = "update_goal", {"status": "complete", "reason": "The offset check passed.", "result": "7"}
        return httpx.Response(200, json=response(None, [{"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}]))

    async def scenario():
        manager = manager_for(settings, skills, lambda c: ModelClient(c, httpx.MockTransport(handle)))
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = (await manager.goals.handle(sid, "/goal --local " + objective))["run_id"]
            await manager.tasks[rid]
            return manager.store.run(rid)
        finally:
            await manager.close()

    report = asyncio.run(asyncio.wait_for(scenario(), 90))
    trace = {"decisions": decisions, "summaries": summaries, "rereads": missed,
             "reductions": len(events(report, "context_compacted")), "status": report["status"]}
    (tmp_path / "delivery-trace.json").write_text(json.dumps(trace, indent=2))
    assert report["status"] == "completed", report["error"]
    assert events(report, "assistant")[-1]["content"] == "7"
    assert len(events(report, "context_summary_attempt")) == len(summaries)
    assert decisions[4]["round"] == 2 and decisions[4]["complete"], trace
    assert len(reads) == len(sources) and all(d.get("complete", True) for d in decisions), trace
    assert len(events(report, "tool_started")) == len(sources) + 2
    assert len(summaries) < len(sources) // 2


def read_exchange(content, *, start=1):
    item = {"path": "record.txt", "start_line": start, "total_lines": start - 1 + len(content.splitlines()),
            "sha256": "c" * 64, "content": content, "truncated": False}
    call = {"type": "function", "id": "request", "function": {"name": "read_file",
            "arguments": json.dumps({"path": item["path"], "start_line": start})}}
    return [{"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": json.dumps({"ok": True, "result": item})}]


@pytest.mark.parametrize("already_archived", [False, True])
def test_cold_resume_keeps_the_pending_exchange_and_durable_notes(settings, already_archived):
    store = Store(settings.state_dir / "resume.sqlite3")
    sid = store.create_session()["id"]
    settings.execution.max_context_chars = 6000
    config = ModelConfig(endpoint="http://fixture", tool_mode="native")
    prompt = "Check pH measurements, without making changes."
    instruction = "Read only. " * 80
    content = "sample row\n" * 260 + "complete"
    notes = "An older observation. " * 140
    records = [{"role": "user", "content": prompt}, {"role": "assistant", "content": "Earlier data. " * 900},
               *read_exchange(content)]
    through = len(records) if already_archived else 2
    original = WorkingContext(store, sid, records, config, settings.execution, None, settings.root)
    original.save(records, through, notes, "extractive")
    records.extend([{"role": "user", "_goal_control": "resume", "content": "/goal resume"},
                    {"role": "user", "_goal_continuation": True, "content": "Continue."}])
    store.save_messages(sid, records)
    saved = store.session(sid)["messages"]
    cold = WorkingContext(store, sid, saved, config, settings.execution, None, settings.root)
    view = asyncio.run(cold.prepare(saved, instruction, [], quiet))
    assert view.characters == len(json.dumps(view.wire)) <= 6000
    assert view.wire[0]["content"].endswith(instruction)
    assert [m["content"] for m in view.wire if m["role"] == "user"].count(prompt) == 1
    result, = [m for m in view.wire if m["role"] == "tool"]
    assert json.loads(result["content"])["result"]["content"] == content
    assert view.wire[view.wire.index(result) - 1]["tool_calls"][0]["id"] == result["tool_call_id"]
    again = WorkingContext(store, sid, saved, config, settings.execution, None, settings.root)
    assert again.covered == through and again.summary == notes
    assert store.session(sid)["messages"] == records


def test_oversized_read_at_round_end_exposes_an_exact_continuation(settings):
    store = Store(settings.state_dir / "range.sqlite3")
    sid = store.create_session()["id"]
    settings.execution.max_context_chars = 6500
    rows = [f"{n}  journal record {n * 3}" for n in range(40, 740)]
    records = [{"role": "user", "content": "Check the journal."}, *read_exchange("\n".join(rows), start=40),
               {"role": "user", "_goal_continuation": True, "content": "Continue."}]
    context = WorkingContext(store, sid, records, ModelConfig(endpoint="http://fixture"),
                             settings.execution, None, settings.root)
    view = asyncio.run(context.prepare(records, "Retain the original data.", [], quiet))
    assert view.characters <= 6500 and view.projected_results == 1
    record = json.loads(next(m["content"] for m in view.wire if m["role"] == "tool"))
    facts, meta = record["result"], record["_bat_compacted"]
    assert facts["start_line"] == 40 and facts["total_lines"] == 739 and facts["truncated"]
    assert facts["sha256"] == "c" * 64
    shown = meta["excerpt"].splitlines()
    assert shown and shown == rows[:len(shown)]
    assert meta["shown_through_line"] == 39 + len(shown)
    assert meta["continue"]["start_line"] == 40 + len(shown)
    assert "read_file" in meta["continue"]["use"]
    single = json.loads(tool_preview(read_exchange("x" * 12000, start=70)[1]["content"], 600))
    assert "shown_through_line" not in single["_bat_compacted"]
    assert single["_bat_compacted"]["continue"]["start_line"] == 70
    assert single["_bat_compacted"]["partial_line"] == "x" * 600


def test_a_large_sibling_does_not_hide_a_fitting_result(settings):
    store = Store(settings.state_dir / "batch.sqlite3")
    sid = store.create_session()["id"]
    settings.execution.max_context_chars = 7000
    call, first = read_exchange("row\n" * 5000)
    source = "data = 42\n" * 240
    other, second = read_exchange(source)
    other["tool_calls"][0]["id"] = second["tool_call_id"] = "second"
    call["tool_calls"].extend(other["tool_calls"])
    records = [{"role": "user", "content": "Check both results."}, call, first, second]
    context = WorkingContext(store, sid, records, ModelConfig(endpoint="http://fixture"),
                             settings.execution, None, settings.root)
    view = asyncio.run(context.prepare(records, "Inspect both.", [], quiet))
    assert view.characters <= 7000 and view.projected_results == 1
    assert [m["tool_call_id"] for m in view.wire[-2:]] == ["request", "second"]
    assert json.loads(view.wire[-1]["content"])["result"]["content"] == source
