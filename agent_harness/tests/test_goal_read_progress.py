"""Goal progress depends on the visible portion of each file revision."""
import asyncio
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.goals import read_span, record_read
from agent_harness.runtime.model import ModelClient
from agent_harness.tests.test_agent_teams import manager_for
from agent_harness.tests.test_context_compaction import request_chars
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_model import response


def test_only_new_returned_prefixes_count_per_path_and_revision():
    seen = {}

    def add(result):
        return record_read(seen, read_span({"ok": True, "result": result}))

    first = dict(path="units.txt", sha256="original", start_line=6, content="kHz\nm", truncated=True)
    second = dict(first, start_line=7, content="mHz", truncated=False)
    assert not add(dict(first, content=""))
    assert not add(dict(first, content="\n  "))
    assert not read_span({"ok": False, "result": first})
    assert add(first)
    assert add(second)
    assert not add(first)
    assert not add(dict(first, content="kHz\nmHz", truncated=False))
    assert add(dict(second, start_line=8))
    assert add(dict(second, sha256="revised"))
    assert add(dict(second, path="more.txt"))
    assert not add(second)


def test_new_ranges_survive_rounds_but_covered_and_empty_reads_stop(settings, skills, tmp_path):
    settings.execution.max_steps = 1
    lines = [f"Station {n}" for n in range(1, 12)]
    (settings.workspace / "stations.txt").write_text("\n".join(lines), encoding="utf-8")
    # Overlap, disjoint range, gap closure, then a read extending beyond EOF.
    fresh = [(1, 3), (3, 5), (7, 9), (5, 7), (10, 20)]
    covered = [(2, 8), (2, 8), (12, 16)]
    attempts = iter(fresh + covered + [(1, 11), (4, 6), (15, 18)])
    received, idle = [], []

    async def scenario():
        async def reply(messages, names, config):
            with manager.store.connect() as db:
                idle.append(db.execute("SELECT idle_rounds FROM goals WHERE session_id=?", (sid,)).fetchone()[0])
            last = next((m for m in reversed(messages) if m["role"] == "tool"), None)
            if last:
                received.append(json.loads(last["content"])["result"]["content"])
            start, end = next(attempts)
            return tool("read_file", path="stations.txt", start_line=start, end_line=end)

        manager = make_manager(settings, skills, reply)
        sid = manager.create_session()["id"]
        try:
            for command, expected in [("/goal --local Inspect the station register.", 8), ("/goal resume", 3)]:
                rid = (await manager.goals.handle(sid, command))["run_id"]
                await manager.tasks[rid]
                report = manager.store.run(rid)
                reads = [e["data"]["result"] for e in report["events"] if e["type"] == "tool_result"]
                trace = {"reads": reads, "idle_before_decision": idle, "received": received, "error": report["error"]}
                (tmp_path / f"ranges-{expected}.json").write_text(json.dumps(trace, indent=2))
                assert report["error"]["code"] == "goal_blocked", trace
                assert len(reads) == expected, trace
                assert manager.goals.get(sid)["status"] == "blocked"
        finally:
            await manager.close()

    asyncio.run(asyncio.wait_for(scenario(), 120))
    assert idle == [0] * 6 + [1, 2, 0, 1, 2]
    assert received[:len(fresh)] == ["\n".join(lines[a-1:b]) for a, b in fresh]


@pytest.mark.parametrize("steps", [1, 4])
def test_preview_only_covers_visible_lines_across_rounds(settings, skills, tmp_path, steps):
    settings.execution.max_steps = steps
    settings.execution.max_context_chars = 32000
    settings.execution.goal_retry_delay = .01
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", tool_mode="native")
    rows = [f"Instrument {n} " + "z" * 870 for n in range(1, 31)]
    (settings.workspace / "catalog.txt").write_text("\n".join(rows), encoding="utf-8")
    objective = "/goal --local Inspect the instrument catalog."
    if steps == 1:
        # Stop on three repeats, then reopen the service and ask for unshown rows.
        ranges = [(1, 30), (1, 1), (1, 1), (1, 1), (13, 13), (14, 14), (15, 15), (16, 16),
                  (13, 16), (1, 1), (14, 15)]
        sessions = [(objective, 4), ("/goal resume", 11)]
    else:
        ranges = [(1, 30)] + [(n, n) for n in range(4, 19)]
        sessions = [(objective, 17)]
    packets = []
    reached = asyncio.Event()

    async def handle(request):
        body = json.loads(request.content)
        assert request_chars(body) <= 32000
        if "tools" not in body:
            return httpx.Response(200, json=response('{"handoff":"Earlier catalog entries inspected."}'))
        visible = [json.loads(m["content"]) for m in body["messages"] if m["role"] == "tool"]
        packets.append({"size": request_chars(body), "latest": visible[-1] if visible else None})
        if steps == 4 and len(packets) > len(ranges):
            reached.set()
            await asyncio.Event().wait()
        start, end = ranges[len(packets) - 1]
        action = tool("read_file", path="catalog.txt", start_line=start, end_line=end)
        return httpx.Response(200, json=response(None, action["tool_calls"]))

    async def scenario():
        sid = None
        for command, expected in sessions:
            manager = manager_for(settings, skills, lambda c: ModelClient(c, httpx.MockTransport(handle)))
            try:
                sid = sid or manager.create_session()["id"]
                rid = (await manager.goals.handle(sid, command))["run_id"]
                if steps == 4:
                    waiter = asyncio.create_task(reached.wait())
                    await asyncio.wait({manager.tasks[rid], waiter}, return_when=asyncio.FIRST_COMPLETED)
                    waiter.cancel()
                    await manager.cancel(rid)
                else:
                    await manager.tasks[rid]
                (tmp_path / "preview.json").write_text(json.dumps(packets, indent=2))
                assert len(packets) == expected
                if steps == 4:
                    assert manager.store.run(rid)["status"] == "cancelled"
                else:
                    assert manager.store.run(rid)["error"]["code"] == "goal_blocked"
            finally:
                await manager.close()

    asyncio.run(asyncio.wait_for(scenario(), 120))
    assert 1 <= packets[1]["latest"]["_bat_compacted"]["shown_through_line"] < 4
    if steps == 1:
        assert [p["latest"]["result"]["content"] for p in packets[5:9]] == rows[12:16]
    else:
        assert [p["latest"]["result"]["content"] for p in packets[2:]] == rows[3:18]


def test_equivalent_previews_keep_idle_bound_on_automatic_recovery(settings, skills):
    settings.execution.max_context_chars = 32000
    settings.execution.max_steps = 1
    settings.execution.goal_retry_delay = .01
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", tool_mode="native")
    text = "\n".join(f"{n} " + "w" * 925 for n in range(32))
    (settings.workspace / "register.txt").write_text(text, encoding="utf-8")
    views = []
    waiting = asyncio.Event()

    async def handle(request):
        body = json.loads(request.content)
        assert request_chars(body) <= 32000
        if "tools" not in body:
            return httpx.Response(200, json=response('{"handoff":"Earlier checks."}'))
        latest = next((m for m in reversed(body["messages"]) if m["role"] == "tool"), None)
        if latest:
            views.append(json.loads(latest["content"])["_bat_compacted"]["shown_through_line"])
        if len(views) == 3:
            waiting.set()
            await asyncio.Event().wait()
        # Varying unseen suffixes cannot manufacture evidence.
        action = tool("read_file", path="register.txt", end_line=32 - len(views) % 3)
        return httpx.Response(200, json=response(None, action["tool_calls"]))

    async def scenario():
        factory = lambda c: ModelClient(c, httpx.MockTransport(handle))
        first = manager_for(settings, skills, factory)
        try:
            sid = first.create_session()["id"]
            rid = (await first.goals.handle(sid, "/goal --local Inspect the register."))["run_id"]
            await asyncio.wait_for(waiting.wait(), 45)
        finally:
            await first.close()
        assert first.store.run(rid)["status"] == "interrupted"
        second = manager_for(settings, skills, factory)
        try:
            await second.goals.recover()
            await second.tasks[rid]
            assert second.store.run(rid)["error"]["code"] == "goal_blocked"
            assert len([r for r in second.store.tool_results(rid) if r["name"] == "read_file"]) == 4
            assert views == [1] * 5
        finally:
            await second.close()

    asyncio.run(asyncio.wait_for(scenario(), 90))
