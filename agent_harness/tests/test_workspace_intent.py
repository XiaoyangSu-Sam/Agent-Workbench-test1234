"""Replay observable operator requests through real local chat and workspace checks."""
import asyncio
import csv
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.result_checks import selection
from agent_harness.runtime.task_scope import TaskScope
from agent_harness.runtime.workspace_intent import effective_request, read_sources, save_paths
from agent_harness.store import Store
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_task_recovery import run_chat


@pytest.fixture(autouse=True)
def chat_store(monkeypatch):
    """One isolated SQLite database per prompt. Workspace reads and writes use real files."""
    url = f"file:{uuid4().hex}?mode=memory&cache=shared"

    def connect(self):
        connection = sqlite3.connect(url, uri=True)
        connection.row_factory = sqlite3.Row
        return connection

    anchor = sqlite3.connect(url, uri=True)
    monkeypatch.setattr(Store, "connect", connect)
    try:
        yield
    finally:
        anchor.close()


def read(path):
    return "read_file", {"path": path}


def write(path, content):
    return "write_file", {"path": path, "content": content, "expected_sha256": ""}


@pytest.mark.parametrize("prompt", [
    "Summarize README.md", "Please summarize README.md", "请总结 README.md",
    "Could you please read README.md?", "请阅读README.md的内容", "Please read report.csv", "Please inspect renderer.py",
])
def test_named_source_is_required(settings, skills, prompt):
    (settings.workspace / "other.txt").write_text("There are 999.")
    run, reply, _ = run_chat(settings, skills, prompt, [read("other.txt"), "There are 999."])
    assert run["status"] == "blocked", reply
    assert "999" not in reply


@pytest.mark.parametrize("mode", ["native", "json"])
def test_only_current_read_qualifies(settings, skills, mode):
    path = settings.workspace / "README.md"
    path.write_text("17 tickets.")

    def external_change(messages):
        path.write_text("18 tickets.")
        return "17 tickets."

    run, reply, calls = run_chat(settings, skills, "Please summarize README.md",
                                 [read(path.name), external_change, read(path.name), "18 tickets."], mode=mode)
    assert run["status"] == "completed" and reply == "18 tickets."
    assert len(calls) == 4


def test_document_read_rechecks_actual_source_bytes(settings, skills):
    path = settings.workspace / "manual.md"
    path.write_bytes(b"revised next")

    def external_change(messages):
        path.write_bytes(b"new version")
        return "The manual says revised next."

    run, reply, _ = run_chat(settings, skills, "Could you read manual.md?",
                             [("read_document", {"path": path.name}), external_change])
    assert run["status"] == "blocked" and "changed" in reply


@pytest.mark.parametrize("path", ["report.csv", "export.csv"])
def test_filename_is_not_a_table_command(settings, skills, path):
    (settings.workspace / path).write_bytes(b"name,number\nsmall,1\n")
    run, reply, _ = run_chat(settings, skills, "Please read " + path,
                             [("read_document", {"path": path}), "One entry."])
    assert run["status"] == "completed", reply


@pytest.mark.parametrize(("answer", "allowed"), [
    ("second.txt", True), ("请改用 second.txt。", True), ("Choose second.txt instead.", True),
    ("first.txt or second.txt", False), ("second.txt, do not read it", False),
])
def test_replacement_for_named_missing_source_must_be_selected(settings, skills, answer, allowed):
    for name in ("first.txt", "second.txt"):
        (settings.workspace / name).write_text(name)
    attempts = iter([tool("read_file", path="gone.txt"), {"role": "assistant", "content": "No data."}])

    async def reply(messages, names, config):
        return next(attempts, {"role": "assistant", "content": "second result"})

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session()["id"]
            initial = manager.start(sid, "Please summarize gone.txt.")
            await manager.tasks[initial]
            assert manager.run(initial)["status"] == "needs_input"
            resumed = manager.start(sid, answer, answer_to=initial)
            await manager.tasks[resumed]
            run = manager.run(resumed)
            assert (run["status"] == "completed") is allowed, run["error"]
            paths = [e["data"]["arguments"]["path"] for e in run["events"] if e["type"] == "tool_requested"]
            assert paths == (["second.txt"] if allowed else [])
        finally:
            await manager.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("prompt", ['Explain the phrase "Please summarize README.md".',
                                    'What does "Export a.csv to b.csv" mean?',
                                    'Translate "Save notes.txt" into Japanese.'])
def test_example_does_not_request_a_file(settings, skills, prompt):
    run, reply, calls = run_chat(settings, skills, prompt, ["Example."])
    assert run["status"] == "completed" and len(calls) == 1


@pytest.mark.parametrize("prompt", ["Please save data.csv", "请保存 data.csv", "请把结果保存到data.csv"])
@pytest.mark.parametrize("claim", ["Saved data.csv.", "已保存 data.csv。", "File data.csv was saved.", "Done."])
def test_save_without_effect_is_not_delivery(settings, skills, prompt, claim):
    run, reply, _ = run_chat(settings, skills, prompt, [claim])
    assert run["status"] == "blocked" and claim not in reply, reply
    assert run["error"]["code"] == "file_save_unconfirmed"


def test_missing_save_can_be_corrected_with_a_real_write(settings, skills):
    run, reply, _ = run_chat(settings, skills, "Save notes.txt", [
        "Saved notes.txt.", write("notes.txt", "Review the balance."), "Saved notes.txt.",
    ])
    assert run["status"] == "completed" and run["error"] is None, reply
    assert (settings.workspace / "notes.txt").read_text() == "Review the balance."
    assert [e["type"] for e in run["events"] if e["type"] in {"completed", "blocked", "error"}] == ["completed"]


def test_save_conflict_keeps_the_tool_failure(settings, skills):
    target = settings.workspace / "notes.txt"
    target.write_text("Earlier draft.")
    run, reply, _ = run_chat(settings, skills, "Save notes.txt", [
        write("notes.txt", "New draft."), "Saved notes.txt.",
    ])
    assert run["status"] == "blocked" and run["error"]["code"] == "task_blocked", reply
    assert "write_file" in reply and "Saved notes.txt." not in reply
    failed = next(e["data"] for e in run["events"]
                  if e["type"] == "tool_result" and e["data"]["name"] == "write_file")
    assert not failed["ok"] and failed["error"]["code"] == "file_conflict"
    assert target.read_text() == "Earlier draft."


def test_save_correction_does_not_mask_a_provider_failure(settings, skills):
    def unavailable(messages):
        raise HarnessError("model_unavailable", "Provider unavailable.", "model")

    run, _, _ = run_chat(settings, skills, "Save notes.txt", ["Saved notes.txt.", unavailable])
    assert run["status"] == "failed" and run["error"]["code"] == "model_unavailable"
    assert run["events"][-1]["type"] == "error"
    assert not any(e["type"] in {"blocked", "completed"} for e in run["events"])
    assert not (settings.workspace / "notes.txt").exists()


@pytest.mark.parametrize("replace", [False, True])
def test_save_requires_current_bytes(settings, skills, replace):
    def final(messages):
        if replace:
            (settings.workspace / "sales.csv").write_text("overwritten")
        return "已保存 sales.csv。"

    run, reply, _ = run_chat(settings, skills, "Save sales.csv", [write("sales.csv", "id\n42\n"), final])
    assert (run["status"] == "completed") is (not replace), reply


def test_save_report_cannot_relabel_a_preexisting_file_as_delivered(settings, skills):
    (settings.workspace / "stale.txt").write_text("old")

    def report(messages):
        source = json.loads(messages[-1]["content"])["receipt"]
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": 1, "receipt": source, "observation": "Report is available."}]}

    run, reply, _ = run_chat(settings, skills, "Please save stale.txt", [
        ("report_task_outcome", {"status": "working", "goal": "Produce report.", "criteria": ["Check stale.txt"]}),
        read("stale.txt"), report, "Here is your report."
    ])
    assert run["status"] != "completed", reply
    assert not any(e["type"] == "task_outcome" and e["data"]["status"] == "completed" for e in run["events"])
    assert (settings.workspace / "stale.txt").read_text() == "old"


def test_observed_write_and_readback_support_formal_completion(settings, skills):
    def report(messages):
        ref = json.loads(messages[-1]["content"])["receipt"]
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": 1, "receipt": ref, "observation": "File contains the requested note."}]}

    run, reply, _ = run_chat(settings, skills, "请保存 note.txt", [
        ("report_task_outcome", {"status": "working", "goal": "Save note.", "criteria": ["Check note.txt"]}),
        write("note.txt", "review"), read("note.txt"), report, "Saved note.txt."
    ])
    assert run["status"] == "completed", reply
    assert any(e["type"] == "task_outcome" and e["data"]["status"] == "completed" for e in run["events"])
    assert (settings.workspace / "note.txt").read_text() == "review"


def test_replacement_verifies_new_source_and_single_file_correction():
    assert read_sources(effective_request("Please cancel the task. Read current.md.")) == ["current.md"]
    assert save_paths(effective_request("Save old.txt\nPlease use new.txt instead.")) == {"new.txt"}
    assert read_sources(effective_request("Read first.md.\nUse second.md instead.")) == ["second.md"]
    assert save_paths("Save report.md with a link to notes.txt.") == {"report.md"}
    assert read_sources('请阅读 "月度报告.md"。') == ["月度报告.md"]


@pytest.mark.parametrize(("prompt", "expected"), [
    ("导出 src.csv 中 status=A 或 status=B 的记录到 dst.csv", "AB"),
    ("Export from src.csv where status=A or status=B to dst.csv", "AB"),
    ("导出 src.csv 中 status=B 的记录到 dst.csv", "B"),
])
@pytest.mark.parametrize("states", ["AB", "B"])
def test_export_filter_replay(settings, skills, prompt, expected, states):
    source = "id,status\n1,A\n2,B\n3,C\n"
    output = "id,status\n" + ("1,A\n" if "A" in states else "") + "2,B\n"
    (settings.workspace / "src.csv").write_bytes(source.encode())
    run, reply, _ = run_chat(settings, skills, prompt, [
        read("src.csv"), write("dst.csv", output), read("dst.csv"), "Exported the requested rows to dst.csv."
    ])
    with (settings.workspace / "dst.csv").open(newline="") as data:
        assert "".join(row["status"] for row in csv.DictReader(data)) == states
    assert (run["status"] == "completed") is (expected == states), reply


def test_literal_alternatives_preserve_duplicates_and_reject_unparsed_conditions():
    rows = [["A", "18"], ["B", "14"], ["C", "30"], ["A", "18"]]
    header = ["State", "Cost"]
    for condition in ("State=A OR State=B", "State = A or B", "State=A或State=B", "State='A' 或者 'B'"):
        assert selection(condition, header, rows) == [rows[0], rows[1], rows[3]]
    assert selection("状态=南方或者状态=北方", ["状态"], [["东部"], ["南方"], ["北方"]]) == [["南方"], ["北方"]]
    for condition in ("State=A and State=B", "State=A except State=B", "State=A OR Cost=30", "State=A,B",
                      "State=A and Cost>15", "State=A 或 未知=1", "State=A 或者 Cost>20", "State != B"):
        with pytest.raises(ValueError):
            selection(condition, header, rows)


@pytest.mark.parametrize(("message", "answer"), [
    ("Toronto", True), ("Use Toronto instead.", True),
    ("取消之前的任务，改算 8+5。", False), ("请取消之前的任务，改算 8+5。", False),
    ("Cancel the previous task. Calculate 8+5.", False), ("Please cancel the previous task. Calculate 8+5.", False),
    ("Could you please stop the current task?", False), ("Please start a new task. Calculate 8+5.", False),
])
def test_pending_question_routing(settings, skills, message, answer):
    async def reply(messages, names, config):
        if sum(m["role"] == "user" for m in messages) == 1:
            return tool("ask_user", question="Which city should I use?")
        return {"role": "assistant", "content": "Understood."}

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session()["id"]
            first = manager.start(sid, "Draft an itinerary for the city I have in mind.")
            await manager.tasks[first]
            assert manager.run(first)["status"] == "needs_input"
            resumed = manager.start(sid, message, answer_to=first, input_id="reply-1")
            await manager.tasks[resumed]
            session = manager.store.session(sid)
            actual = [m for m in session["messages"] if m["role"] == "user"][-1]
            assert ("_input_answer" in actual) is answer
            assert not manager.pending_input(session)
            with pytest.raises(HarnessError):
                manager.start(sid, "Toronto", answer_to=first)
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_polite_resume_retains_restrictions_and_clear_replacement_resets(settings):
    history = [{"role": "user", "content": "Protect stable. Work only in candidate."}]
    for leaf in ("stable", "candidate"):
        (settings.workspace / leaf).mkdir()
    for prompt in ("Please continue.", "请继续。", "Could you resume?"):
        scope = TaskScope(history, [prompt], settings.workspace)
        with pytest.raises(HarnessError):
            scope.validate("write_file", {"path": "stable/x"}, "write")
        scope.validate("write_file", {"path": "candidate/x"}, "write")
    fresh = TaskScope(history, ["Please cancel the previous task. New task."], settings.workspace)
    assert not fresh.prior


def test_continue_does_not_authorize_a_declined_mutation_or_trust_embedded_data(settings):
    refusal = {"ok": False, "error": {"code": "approval_denied"}}
    history = [{"role": "user", "content": "Save old.txt."}, {"role": "tool", "content": json.dumps(refusal)}]
    resumed = TaskScope(history, ["Please continue."], settings.workspace)
    with pytest.raises(HarnessError):
        resumed.validate("run_command", {"argv": ["python", "edit.py"]}, "execute")
    resumed.validate("read_file", {"path": "old.txt"}, "read")
    fresh = TaskScope(history, ["Please start a new task. Save note.txt."], settings.workspace)
    fresh.validate("write_file", {"path": "note.txt"}, "write")
    history[-1]["content"] = json.dumps({"ok": True, "result": refusal})
    assert not TaskScope(history, ["Continue."], settings.workspace).hold


@pytest.mark.parametrize("prompt", ["Please cancel the previous task.", "请停止。", "No thanks.",
                                    "Read-only. No edits.", "Why did you choose that target?"])
def test_stop_or_refusal_prevents_dispatch(settings, skills, prompt):
    run, reply, _ = run_chat(settings, skills, prompt, [write("danger.txt", "not authorized"), "Done."])
    assert run["status"] != "completed", reply
    assert not (settings.workspace / "danger.txt").exists()
    assert not any(e["type"] == "tool_started" for e in run["events"])


def test_export_source_is_preserved(settings, skills):
    path = settings.workspace / "sales.csv"
    path.write_bytes(b"id,state\n1,A\n2,B\n")
    previous = path.read_bytes()
    command, args = write("sales.csv", "id,state\n2,B\n")
    args["expected_sha256"] = sha256(previous).hexdigest()
    run, _, _ = run_chat(settings, skills, "Export from sales.csv to report.csv where state=A or state=B.",
                         [read("sales.csv"), (command, args), "Done."])
    assert path.read_bytes() == previous
    assert run["status"] != "completed"
