"""Ordinary chat delivery with real runner receipts and scripted decisions."""
import asyncio
import json
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.git_workflow import GitWorkflow
from agent_harness.runtime.coding_evidence import annotate
from agent_harness.runtime.manager import StepBudget
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_feature_delivery import FIXED, NEW, PROMPT, prepare, run, verdict, write
from agent_harness.tests.test_runner_values import run as execute
from agent_harness.tests.test_task_recovery import run_chat


REQUEST = "Run the project tests and check the narrower selection."
WORK = ("report_task_outcome", {"status": "working", "goal": REQUEST, "criteria": ["Run the tests."]})
SUITE = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", "test_meter.py"]})
ONE = ("run_command", {"argv": [*SUITE[1]["argv"][:-1], "test_meter.Meter.test_width"]})
CHECKS = """import unittest

class Meter(unittest.TestCase):
    def test_width(self):
        self.assertEqual(len('sky'), 3)

    def test_height(self):
        self.assertEqual(11 + 5, 16)

    def test_empty(self):
        self.assertFalse('')
"""


def report(*rows):
    def complete(messages):
        receipts = [json.loads(m["content"])["receipt"] for m in messages if m["role"] == "tool"
                    and "receipt" in json.loads(m["content"])]
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": condition, "receipt": receipts[index], "observation": observation}
            for condition, index, observation in rows
        ]}
    return complete


@pytest.mark.parametrize("explicit", [False, True])
def test_distinct_measured_counts_in_a_single_answer(settings, skills, explicit):
    (settings.workspace / "test_meter.py").write_text(CHECKS)
    steps = [WORK, SUITE, ONE, report((1, 0, "3 tests passed."), (1, 1, "1 test passed."))] if explicit else [SUITE, ONE]
    reply = "test_meter.py had 3 tests passed. The focused run had 1 passed."
    state, answer, _ = run_chat(settings, skills, REQUEST, [*steps, reply])
    assert state["status"] == "completed" and answer == reply, answer


@pytest.mark.parametrize("repair", [False, True])
def test_review_and_delivery_fit_the_remaining_budget(settings, skills, repair):
    settings.execution.max_steps = 7 + int(repair)
    packets = []
    work = ("report_task_outcome", {"status": "working", "goal": PROMPT,
                                     "criteria": ["Modify cli.py.", "Observe the new option."]})
    complete = report((1, -2, "Changed cli.py."), (2, -1, "The new option prints NEW."))
    partial = [report((1, -2, "Changed cli.py."))] if repair else []
    state, answer, calls = run_chat(settings, skills, PROMPT, [
        work, *prepare(settings), write(FIXED), run(NEW), *partial, complete, verdict(packets),
    ])
    assert "independent review" in calls[-2].lower() and "2 model steps" in calls[-2]
    assert state["status"] == "completed" and "The new option prints NEW." in answer
    assert len(calls) == settings.execution.max_steps and len(packets) == 1


def measure(fx, command):
    name, args = command

    async def perform():
        return execute(fx.root, args["argv"])

    result = asyncio.run(fx.changes.observe(name, args, perform))
    key = fx.outcome.observe(name, args, {"ok": True, "result": result})
    annotate(fx.outcome.receipts[key], fx.changes, name, args, result)
    return key


def evidence(ref, text):
    return {"criterion": 1, "receipt": ref, "observation": text}


def test_current_discovery_and_case_receipts_are_not_interchangeable(settings, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    fx = Fixture(settings, REQUEST)
    fx.outcome.report("working", goal=REQUEST, criteria=["Run the tests."])
    source = fx.root / "test_meter.py"
    source.write_text(CHECKS.replace("len('sky'), 3", "len('sky'), 4"))
    failed = measure(fx, ONE)
    source.write_text(CHECKS)
    all_cases = measure(fx, ("run_command", {"argv": [*SUITE[1]["argv"][:-1], "discover"]}))
    one = measure(fx, ONE)
    full_text = "Full suite, 3 tests passed."
    case_text = "Focused run of test_meter.Meter.test_width had 1 test passed."
    rows = [evidence(all_cases, full_text), evidence(one, case_text)]
    answer = "The baseline failed. Full suite 3 passed and focused test 1 passed."
    assert not fx.coding.problem(answer, rows)
    assert fx.coding.problem(answer, [evidence(one, full_text), evidence(all_cases, case_text)])
    assert fx.coding.problem(answer, [evidence(all_cases, full_text), evidence(failed, case_text)])
    for wrong in (
            "Full suite 1 passed. Focused run 3 passed.", "4 passed.", "pytest had 3 passed.",
            "test_meter.Meter.test_empty had 1 test passed.", f"Receipt {one} had 3 passed."):
        assert fx.coding.problem(wrong, rows), wrong
    index = fx.coding.evidence_index()
    assert index["checks"][all_cases]["scope"] == "full" and index["checks"][one]["scope"] == "focused"
    assert failed not in index["checks"] and fx.outcome.receipts[failed]["status"] == "failed"
    fx.outcome.receipts[one]["check"] = {"phase": "baseline", "passed": True,
                                         "revision": fx.coding.workspace_revision()}
    assert fx.coding.problem(answer, rows)
    source.write_text(CHECKS + "\n")
    assert fx.coding.problem(answer, rows) and not fx.coding.evidence_index()["checks"]


def test_budget_guidance_is_local_and_cannot_extend_the_limit():
    budget = StepBudget(2)
    budget.claim()
    assert budget.remaining == 1
    budget()
    assert budget.remaining == 0
    with pytest.raises(HarnessError, match="shared model-step limit"):
        budget()
    task = TaskOutcome()
    assert not task.delivery_guidance({}, 1)
    task.report("working", goal="Measure a test result.", criteria=["Run the test."])
    index = {"checks": {"current": {"passed": 1}}}
    assert not task.delivery_guidance(index, 8)
    assert "completed" in task.delivery_guidance(index, 2)
    task.status = "completed"
    assert not task.delivery_guidance(index, 2)


def test_exact_command_and_request_are_binding_even_for_a_real_suite_member(settings):
    fx = Fixture(settings, "Run the tests.")
    (fx.root / "test_meter.py").write_text(CHECKS)
    measure(fx, ("run_command", {"argv": [*SUITE[1]["argv"][:-1], "discover"]}))
    claim = "python -m unittest test_meter.Meter.test_width"
    assert fx.coding.problem(claim + " — 3 passed.")
    assert not fx.coding.problem("Full suite, including test_meter.Meter.test_width, 3 tests passed.")
    assert not fx.coding.problem("The suite covers test_meter.Meter.test_width with 3 tests passed.")
    assert fx.coding.problem("For test_meter.Meter.test_width, 3 tests passed.")
    assert fx.coding.problem("test_meter.py::Meter::test_width — 3 passed.")
    assert not fx.coding.problem("python -m unittest discover — 3 passed.")
    for accurate, wrong in (
        ("测试共 3 个全部通过。", "测试共 20 个全部通过。"),
        ("退出码 0，3 项测试通过。", "退出码 0，9 项测试通过。"),
        ("Passed all 3 tests.", "Passed all 7 tests."),
        ("3 test cases passed.", "17 test cases passed."),
    ):
        assert not fx.coding.problem(accurate), accurate
        assert fx.coding.problem(wrong), wrong
    assert not fx.coding.problem("Checked 27 rows. 3 tests passed.")
    measure(fx, ONE)
    assert not fx.coding.problem(claim + " — 1 passed.")
    assert not fx.coding.problem("For test_meter.Meter.test_width, 1 test passed.")
    assert fx.coding.problem("For test_meter.Meter.test_width, 3 tests passed.")
    assert fx.coding.problem(claim + " — 3 passed.")
    fx.coding.request = "Run the full test suite with pytest."
    assert fx.coding.problem("1 test passed.")
    fx.coding.request = "Run the full test suite with unittest."
    assert not fx.coding.problem("3 tests passed.")


def test_file_counts_can_be_verified_separately(settings):
    fx = Fixture(settings, "Run test_meter.py and test_axis.py separately and report each count.")
    (fx.root / "test_meter.py").write_text(CHECKS)
    (fx.root / "test_axis.py").write_text(CHECKS.split("    def test_empty")[0])
    fx.outcome.report("working", goal=fx.coding.request, criteria=["Run both tests."])
    claim = "test_meter.py — 3 passed. test_axis.py — 2 passed."
    meter = measure(fx, SUITE)
    assert fx.coding.problem(claim)
    axis = measure(fx, ("run_command", {"argv": [*SUITE[1]["argv"][:-1], "test_axis.py"]}))
    rows = [evidence(meter, "test_meter.py — 3 passed."), evidence(axis, "test_axis.py — 2 passed.")]
    assert not fx.coding.problem(claim, rows)
    assert fx.coding.problem("test_meter.py — 2 passed. test_axis.py — 3 passed.", rows)


@pytest.fixture
def unavailable_read(monkeypatch):
    async def unavailable(self, **kwargs):
        raise HarnessError("source_unavailable", "Repository information unavailable.", "source_control")

    monkeypatch.setattr(GitWorkflow, "status", unavailable)
    return "git_status", {"diff": "working"}


@pytest.mark.parametrize("case", ["optional", "required", "unconfirmed"])
def test_only_an_auxiliary_read_can_yield_to_a_confirmed_result(settings, skills, case, unavailable_read):
    source = settings.workspace / "line.txt"
    source.write_bytes(b"east\n")
    prompt = "Replace east with west in line.txt and report the final direction."
    if case == "required":
        prompt += " Also report the repository status."
    read = ("read_file", {"path": source.name})
    steps = [unavailable_read, read, write("west\n", "east\n", source.name)]
    if case != "unconfirmed":
        steps.append(read)
    state, answer, _ = run_chat(settings, skills, prompt, [*steps, "West."])
    assert any(e["type"] == "tool_result" and e["data"]["name"] == "git_status" and not e["data"]["ok"]
               for e in state["events"])
    assert (state["status"] == "completed") == (case == "optional"), answer
    if case == "optional":
        assert answer == "West."


def test_an_old_optional_read_does_not_hide_the_active_verification_gap(settings, skills, unavailable_read):
    settings.execution.max_steps = 2
    state, answer, _ = run_chat(settings, skills, PROMPT, [
        unavailable_read, ("write_file", {"path": "cli.py", "content": FIXED}),
    ])
    assert state["status"] == "blocked" and "plan_feature" in answer, answer
    assert not (settings.workspace / "cli.py").exists()


@pytest.mark.parametrize("correcting", [False, True])
def test_new_plan_feedback_and_cosmetic_changes_have_different_limits(settings, skills, correcting):
    read, (name, plan) = prepare(settings)
    rejected = {**plan, "protected": [NEW]}
    proposals = [{**rejected, "reason": f"Attempt {i}."} for i in range(3)]
    if correcting:
        proposals[1] = {**rejected, "impact": "shared"}
        proposals[2] = {**plan, "scenario": {**NEW, "argv": [sys.executable, "-c", "print(3)"]}}
    packets = []
    state, answer, _ = run_chat(settings, skills, PROMPT, [
        read, *((name, item) for item in proposals), (name, plan), write(FIXED), run(NEW), "Ready.", verdict(packets)
    ])
    findings = [e["data"]["error"]["message"] for e in state["events"] if e["type"] == "tool_result"
                and e["data"].get("error", {}).get("code") == "feature_plan_invalid"]
    assert len(findings) == 3 and len(set(findings)) == (3 if correcting else 1), findings
    assert (state["status"] == "completed") == correcting, (answer, findings)
    assert len(packets) == int(correcting)


@pytest.mark.parametrize("correction", ["none", "replace", "repeat"])
def test_independent_review_checks_the_operator_reply(settings, skills, correction):
    request = PROMPT + " Tell me the exact console output from the new option."
    unrelated = "The local folder is ready."
    accurate = "The new option prints NEW."
    missing = "The answer omits the console output explicitly requested by the operator."
    packets = []

    def review(messages):
        packet = json.loads(messages[1]["content"])
        assert "proposed_answer" in messages[0]["content"] and packet["request"] == request
        assert packet["observations"][0]["actual"] == "NEW"
        accepted = packet["proposed_answer"] == accurate
        return verdict(packets, accepted, "The output matches." if accepted else missing)(messages)

    steps = [*prepare(settings), write(FIXED), run(NEW)]
    if correction != "none":
        steps += [unrelated, review]
    steps.extend([unrelated if correction == "repeat" else accurate, review])
    state, reply, calls = run_chat(settings, skills, request, steps)
    expected = [unrelated] if correction != "none" else []
    if correction != "repeat":
        expected.append(accurate)
    assert [p["proposed_answer"] for p in packets] == expected, reply
    assert len(calls) == {"none": 6, "replace": 8, "repeat": 7}[correction]
    if correction != "none":
        assert missing in calls[6]
    if correction == "repeat":
        assert state["status"] == "blocked" and missing in reply
    else:
        assert state["status"] == "completed" and reply.startswith(accurate)
    assert unrelated not in reply


def test_review_can_request_a_user_reply_after_structured_evidence(settings, skills):
    request = PROMPT + " Tell me what the new option prints."
    work = ("report_task_outcome", {"status": "working", "goal": request,
                                     "criteria": ["Modify cli.py.", "Observe the new option."]})
    complete = report((1, -2, "Changed cli.py."), (2, -1, "The command succeeded."))
    correction = "The new option prints NEW."
    finding = "The requested output is missing from the answer."
    packets = []
    state, answer, calls = run_chat(settings, skills, request, [
        work, *prepare(settings), write(FIXED), run(NEW), complete, verdict(packets, False, finding),
        correction, verdict(packets),
    ])
    assert state["status"] == "completed" and answer.startswith(correction), answer
    assert [p["proposed_answer"] for p in packets] == ["Changed cli.py.\n\nThe command succeeded.", correction]
    assert packets[0]["revision"] == packets[1]["revision"] and finding in calls[7]
    assert len(calls) == 9 and "The command succeeded." not in answer
    assert sum(event["type"] == "task_outcome" and event["data"]["status"] == "completed"
               for event in state["events"]) == 1
