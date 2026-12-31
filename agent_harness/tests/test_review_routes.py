"""Ordinary coding turns, local files and processes, scripted model and reviewer."""
import asyncio
import json
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.task_recovery import TaskRecovery
from agent_harness.tests.test_delivery_evidence import report
from agent_harness.tests.test_feature_delivery import prepare, run, verdict, write
from agent_harness.tests import test_feature_direct as repair
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_task_recovery import run_chat


OWNER = "banner.py"
BEFORE = "print('week')\n"
AFTER = "import sys\nprint('month' if 'long' in sys.argv else 'week')\n"
TASK = "Add a feature in banner.py for the long option. Check its output and tell me what it prints."
CASE = {"behavior": "Show the long interval", "argv": [sys.executable, "-B", OWNER, "long"], "expected": "month"}
ANSWER = "The long option prints month."
WORK = ("report_task_outcome", {"status": "working", "goal": TASK,
                                "criteria": ["Change banner.py.", "Observe the long option."]})
SEARCH = ("search_files", {"query": "week", "path": "obsolete"})


def candidate(settings):
    return [*prepare(settings, path=OWNER, scenario=CASE, old=BEFORE), write(AFTER, BEFORE, OWNER), run(CASE)]


@pytest.mark.parametrize("lookup", [SEARCH, ("list_files", {"path": "obsolete"}),
                                     ("read_file", {"path": "obsolete/old.py"}),
                                     ("search_files", {"pattern": "week"})])
def test_unrequested_lookup_is_history_only_after_verified_alternate_route(settings, skills, lookup):
    packets = []
    state, reply, calls = run_chat(settings, skills, TASK, [
        lookup, ("list_files", {}), *candidate(settings), ANSWER, verdict(packets),
    ])
    assert state["status"] == "completed" and reply.startswith(ANSWER), reply
    assert packets[0]["proposed_answer"] == ANSWER and len(packets) == 1
    results = [e["data"] for e in state["events"] if e["type"] == "tool_result"]
    assert not results[0]["ok"] and results[-1]["result"]["exit_code"] == 0
    assert "preceding operation failed" not in calls[-2] and "obsolete" not in reply


@pytest.mark.parametrize("working", [True, False])
@pytest.mark.parametrize("route", ["direct", "answer", "citations", "repair"])
def test_feature_review_never_depends_on_a_draft_registration(settings, skills, working, route):
    packets = []
    steps = ([WORK] if working else []) + candidate(settings)
    if route == "answer":
        steps.append(("report_task_outcome", {"status": "completed", "answer": ANSWER}))
    elif route == "citations":
        steps.append(report((1, -2, "Changed banner.py."), (2, -1, ANSWER)))
    else:
        if route == "repair":
            steps.append(("report_task_outcome", {"status": "completed", "evidence": [
                {"criterion": 1, "receipt": "invented", "observation": "Printed week."}]}))
        steps.append(ANSWER)
    settings.execution.max_steps = len(steps) + 1
    state, reply, calls = run_chat(settings, skills, TASK, [*steps, verdict(packets)])
    assert state["status"] == "completed" and ANSWER in reply, reply
    assert len(packets) == 1 and ANSWER in packets[0]["proposed_answer"]
    assert not any("No working report" in instruction for instruction in calls)
    assert len(calls) == settings.execution.max_steps
    assert sum(e["type"] == "tool_started" and e["data"]["name"] == "run_command" for e in state["events"]) == 1


@pytest.mark.parametrize("case", ["missing", "mandatory", "failed", "forged", "review"])
def test_discovery_cannot_replace_a_required_result(settings, skills, case):
    task = TASK
    steps = [SEARCH, *candidate(settings)]
    if case == "mandatory":
        task += " Also read rules.txt."
        steps.insert(1, ("read_file", {"path": "rules.txt"}))
    elif case == "missing":
        steps.pop()
    elif case == "failed":
        steps.append(("run_command", {"argv": [sys.executable, "-B", "-c", "raise SystemExit(9)"]}))
    if case == "forged":
        steps.append(("report_task_outcome", {"status": "completed", "answer": ANSWER,
            "evidence": [{"receipt": "invented", "criterion": 1, "observation": ANSWER}]}))
    else:
        steps.append(ANSWER)
    packets = []
    if case == "review":
        steps.append(verdict(packets, False, "The alternate mode is incomplete."))
    settings.execution.max_steps = len(steps)
    state, reply, _ = run_chat(settings, skills, task, steps)
    assert state["status"] != "completed" and ANSWER not in reply, reply
    assert len(packets) == (case == "review")
    assert {"mandatory": "rules.txt", "missing": CASE["behavior"], "failed": "exit code 9",
            "review": "alternate mode", "forged": "successful results"}[case] in reply, reply
    assert not any(e["type"] == "task_outcome" and e["data"]["status"] == "completed" for e in state["events"])


def test_uncertain_effect_after_lookup_blocks_retry_and_delivery():
    failure = TaskRecovery(TASK)
    failure.record(*SEARCH, "read", {"ok": False, "error": {"code": "file_not_found", "message": "Missing."}})
    failure.record("write_file", {"path": OWNER}, "write", {"ok": False, "error": {
        "code": "write_outcome_unknown", "message": "Uncertain write."}})
    failure.record("read_file", {"path": OWNER}, "read", {"ok": True, "result": {"path": OWNER}})
    assert failure.uncertain and "Uncertain write" in failure.problem
    with pytest.raises(HarnessError, match="uncertain"):
        failure.check_retry("write_file", {"path": OWNER}, "write")


@pytest.mark.parametrize("code,stage", [("approval_denied", "approval"), ("path_denied", "tool"),
                                        ("task_target_changed", "scope"), ("file_not_found", "security")])
def test_restricted_read_cannot_become_an_optional_lookup(code, stage):
    failure = TaskRecovery(TASK)
    failure.record(*SEARCH, "read", {"ok": False, "error": {"code": code, "stage": stage, "message": "Denied."}})
    assert not failure.feature_lookup(OWNER)


@pytest.mark.parametrize(("requested", "lookup", "corrected"), [
    ("terms.txt", "./terms.txt", "terms.txt"),
    ("./terms.txt", "terms.txt", "./terms.txt"),
    ("guide/terms.txt", "guide/./terms.txt", "guide/terms.txt"),
])
def test_named_source_identity_survives_path_aliases(requested, lookup, corrected):
    state = TaskRecovery(f"Change banner.py and read {requested}.")
    state.record("read_file", {"path": lookup}, "read", {"ok": False, "error": {
        "code": "file_not_found", "message": "Missing."}})
    assert state.requires_named_source() and not state.feature_lookup(OWNER)
    state.record("read_file", {"path": OWNER}, "read", {"ok": True, "result": {"path": OWNER}})
    assert state.requires_named_source()
    state.record("read_file", {"path": corrected}, "read", {"ok": True, "result": {"path": corrected}})
    assert not state.problem


def test_required_search_follows_its_exact_query_to_a_corrected_root():
    state = TaskRecovery("Update banner.py and search for the exact symbol PERIOD_CODE.")
    args = {"query": "PERIOD_CODE", "path": "obsolete"}
    state.record("search_files", args, "read", {"ok": False, "error": {
        "code": "file_not_found", "message": "Missing."}})
    assert not state.feature_lookup(OWNER)
    response = {"ok": True, "result": {"matches": []}}
    state.record("search_files", dict(args, query="OTHER"), "read", response)
    state.record("search_files", dict(args, path=".", ignore_case=True), "read", response)
    assert state.problem
    state.record("search_files", {"query": args["query"]}, "read", response)
    assert not state.problem


def test_verified_owner_read_after_using_a_file_as_a_folder(settings, skills):
    lookup = ("search_files", {"path": OWNER, "query": "week"})
    packets = []
    state, reply, _ = run_chat(settings, skills, TASK, [
        lookup, *candidate(settings), ANSWER, verdict(packets)])
    assert state["status"] == "completed" and reply.startswith(ANSWER), reply
    assert len(packets) == 1 and packets[0]["scope"]["owner"] == OWNER


def test_review_blocker_keeps_current_counts_without_a_success_claim(settings, skills):
    repair.prepare(settings)
    packets = []
    settings.execution.max_steps = 7
    gap = "The explanation omits a required detail."
    state, reply, _ = run_chat(settings, skills, repair.REQUEST, [
        repair.READ, repair.READ_TEST, repair.RUN, repair.WRITE, repair.RUN, "Ready.", verdict(packets, False, gap)])
    assert state["status"] == "blocked" and gap in reply, reply
    assert packets[0]["revision"] in reply and "2 passed" in reply and "unittest" in reply
    assert "Ready for user testing" not in reply


def test_compacted_correction_and_rejected_draft_reach_the_next_decision(settings, skills):
    settings.execution.max_context_chars = 32000
    correction = "In the reply name the option as well as its result."
    draft = "The displayed interval is month."
    finding = "Please identify the option."
    (settings.workspace / "notes.txt").write_text("Background. " * 2400)
    packets, inputs = [], []
    steps = iter([WORK, *candidate(settings), ("read_file", {"path": "notes.txt"}), draft,
                  verdict(packets, False, finding), json.dumps({"text": ANSWER}), verdict(packets)])

    async def scenario():
        entered, resume = asyncio.Event(), asyncio.Event()

        async def respond(messages, names, config):
            if not entered.is_set():
                entered.set()
                await resume.wait()
                return {"role": "assistant", "content": "Superseded proposal."}
            inputs.append(messages[0]["content"])
            action = next(steps)
            if callable(action):
                action = action(messages)
            if isinstance(action, str):
                return {"role": "assistant", "content": action}
            return tool(action[0], **action[1])

        manager = make_manager(settings, skills, respond)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = manager.start(sid, TASK)
            await asyncio.wait_for(entered.wait(), 20)
            manager.queue_run_message(rid, "format", correction, "steer")
            resume.set()
            await manager.tasks[rid]
            return manager.run(rid), manager.store.session(sid)["messages"][-1]["content"]
        finally:
            await manager.close()

    state, reply = asyncio.run(scenario())
    assert state["status"] == "completed" and reply.startswith(ANSWER), (state.get("error"), reply)
    assert any(e["type"] == "context_compacted" for e in state["events"])
    assert all(v in inputs[-2] for v in (draft, finding, TASK, correction))
    assert [p["operator_instructions"] for p in packets] == [[TASK, correction]] * 2
    assert packets[0]["command_outputs"] == packets[1]["command_outputs"]
    assert packets[1]["proposed_answer"] == json.dumps({"text": ANSWER})
    assert "Superseded proposal" not in reply and '"text"' not in reply
