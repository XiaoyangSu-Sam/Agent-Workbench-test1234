"""A reproduced failure and a verified correction require different receipts."""
import asyncio
import json
import re
import sys

import pytest

from agent_harness.runtime.coding_evidence import CodingEvidence, annotate
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.runtime.task_scope import TaskScope
from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_delivery_evidence import measure
from agent_harness.tests.test_feature_delivery import verdict, write
from agent_harness.tests.test_task_recovery import run_chat


SOURCE = "def crosses(start, end):\n    return start > end\n"
FIXED = SOURCE.replace(">", ">=")
OWNER = "tides.py"
CHECK = "test_tides.py"
TEST = ("import unittest\nfrom tides import crosses\nclass Clock(unittest.TestCase):\n"
        "    def test_boundary(self): self.assertTrue(crosses(5, 5))\n"
        "    def test_order(self): self.assertFalse(crosses(1, 9))\n")
REQUEST = "Reproduce the problem. Fix tides.py. Run the tests and report both results."
CRITERIA = ["Run the original tests.", "Fix tides.py.", "Run the tests again."]
WORK = {"status": "working", "goal": REQUEST, "criteria": CRITERIA}
ARGV = [sys.executable, "-B", "-m", "unittest"]


def prepare(root):
    (root / OWNER).write_bytes(SOURCE.encode())
    (root / CHECK).write_bytes(TEST.encode())


def evidence(old, edit, fresh):
    return [{"criterion": 1, "receipt": old, "phase": "baseline",
             "observation": "At the start 1 of 2 tests passed. The boundary failed."},
            {"criterion": 2, "receipt": edit, "observation": "Fixed tides.py."},
            {"criterion": 3, "receipt": fresh, "observation": "2 tests passed."}]


def exercise(settings, selector=CHECK):
    fx = Fixture(settings, REQUEST)
    prepare(fx.root)
    fx.outcome.bind(TaskScope([], [REQUEST], fx.root))
    fx.outcome.report(**WORK)
    fx.invoke(("read_file", {"path": OWNER}))
    fx.invoke(("read_file", {"path": CHECK}))
    fx.feature.freeze()
    first = ("run_command", {"argv": [*ARGV, selector]})
    before = measure(fx, first)
    # Use the actual delta and the unchanged assertion file without inventing a plan.
    name, args = write(FIXED, SOURCE, OWNER)

    async def perform():
        return fx.files.write_file(**args)

    result = asyncio.run(fx.changes.observe(name, args, perform))
    edit = fx.outcome.observe(name, args, {"ok": True, "result": result})
    annotate(fx.outcome.receipts[edit], fx.changes, name, args, result)
    after = measure(fx, ("run_command", {"argv": [*ARGV, selector, "-q"]}))
    return fx, before, edit, after


@pytest.mark.parametrize("selector", [CHECK, "discover"])
def test_reproduction_survives_an_unrelated_read_and_checkpoint(settings, selector):
    fx, old, edit, fresh = exercise(settings, selector)
    for i in range(9):
        fx.outcome.observe("read_file", {"path": f"item{i}.txt"}, {"ok": True, "result": {"value": i}})
    task = TaskOutcome(json.loads(json.dumps(fx.outcome.checkpoint())))
    task.bind(TaskScope([], [REQUEST], fx.root))
    coding = CodingEvidence(fx.changes, REQUEST, task, ["edit_file"])
    rows = evidence(old, edit, fresh)
    assert not task.completion_issue(rows)
    assert not coding.problem("", rows)
    pair, = coding.phase_evidence()
    assert pair["baseline"]["receipt"] == old and pair["current"]["receipt"] == fresh
    assert pair["baseline"]["revision"] != pair["current"]["revision"]
    assert pair["baseline"]["failed"] == [CHECK + "::Clock::test_boundary"]
    assert pair["baseline"]["passed"] == 1 and pair["current"]["passed"] == 2
    assert sys.executable not in json.dumps(pair)
    index = coding.evidence_index()
    assert old not in index["checks"] and fresh in index["checks"]
    hint = task.guidance(REQUEST, index)
    assert old in hint and fresh in hint and REQUEST in hint
    assert not task.report_feedback({"evidence": rows}, index)["unusable_receipts"]
    task.report("completed", evidence=rows)
    assert task.completed


def test_wrong_phase_or_missing_proof_never_qualifies(settings):
    fx, old, edit, fresh = exercise(settings)
    rows = evidence(old, edit, fresh)
    assert not fx.outcome.completion_issue(rows)
    assert fx.outcome.completion_issue(evidence(fresh, edit, old))
    assert fx.outcome.completion_issue(evidence(old, edit, edit))
    assert fx.outcome.completion_issue([{**r, "phase": "current"} for r in rows])
    assert fx.coding.problem("", evidence(old, edit, edit))
    for text in ["2 tests passed.", "1 of 5 tests passed.", "pytest passed 1 test.",
                 "test_different.py had 1 test passed.", "Full suite had 1 test passed."]:
        assert fx.coding.problem("", [{**rows[0], "observation": text}, *rows[1:]])
    for text in ["1 test passed.", "2 of 3 tests passed."]:
        assert fx.coding.problem("", [*rows[:2], {**rows[2], "observation": text}])
    named = "test_tides.Clock.test_boundary failed."
    assert not fx.coding.problem("", [{**rows[0], "observation": named}, *rows[1:]])
    assert fx.coding.problem("", [{**rows[0], "observation": named.replace("boundary", "order")}, *rows[1:]])
    assert fx.coding.problem("", [{**rows[0], "criterion": 2}, {**rows[1], "criterion": 1}, rows[2]])
    assert not fx.coding.problem("", rows)
    for key, value in [("historical", True), ("failed_counts", []), ("failed_revision", "wrong")]:
        rec = fx.outcome.receipts[old]
        original = rec.get(key)
        rec[key] = value
        assert fx.coding.problem("", rows)
        rec[key] = original
    (fx.root / OWNER).write_bytes(SOURCE.encode())
    assert not fx.coding.phase_evidence() and fx.coding.problem("", rows)


def test_selection_and_later_failure_cannot_be_hidden_by_a_pass(settings):
    fx, old, edit, fresh = exercise(settings)
    other = measure(fx, ("run_command", {"argv": [*ARGV, "discover"]}))
    assert fx.outcome.completion_issue(evidence(old, edit, other))
    assert fx.coding.problem("", evidence(old, edit, other))
    # A different current pass does not supersede this pair.
    assert not fx.coding.problem("", evidence(old, edit, fresh))
    failure = fx.outcome.observe("run_command", {}, {"ok": True, "result": {"exit_code": 1}})
    fx.outcome.receipts[failure].update(failed_tests=[CHECK],
                                        failed_revision=fx.outcome.receipts[fresh]["test"]["revision"])
    assert not fx.coding.phase_evidence()
    assert fx.outcome.completion_issue(evidence(old, edit, fresh))
    assert fx.coding.problem("", evidence(old, edit, fresh))


def test_a_correction_invalidates_the_old_pair_and_keeps_the_operator_text(settings):
    fx, old, edit, fresh = exercise(settings)
    correction = "Include the exact boundary value and keep both test cases."
    task = TaskOutcome(fx.outcome.checkpoint(), [correction])
    task.bind(TaskScope([], [REQUEST, correction], fx.root))
    coding = CodingEvidence(fx.changes, REQUEST + "\n" + correction, task, ["edit_file"])
    assert not coding.phase_evidence()
    assert task.completion_issue(evidence(old, edit, fresh))
    text = task.guidance(REQUEST, coding.evidence_index())
    assert REQUEST in text and correction in text


def test_real_report_can_separate_reproduction_from_delivery(settings, skills):
    prepare(settings.workspace)
    settings.execution.max_context_chars = 58000
    (settings.workspace / "notes.txt").write_text("".join(f"{n} " + "x" * 5100 + "\n" for n in range(7)))
    command = ("run_command", {"argv": [*ARGV, CHECK]})
    packets = []

    def complete(messages):
        # Recover both IDs from the actual model view after compaction.
        system = messages[0]["content"]
        assert REQUEST in system
        old, fresh = re.search(r"baseline ([0-9a-f]{12}) @.*current ([0-9a-f]{12}) @", system).groups()
        edit = re.search(r'"tides\.py": "([0-9a-f]{12})"', system)[1]
        return "report_task_outcome", {"status": "completed", "evidence": evidence(old, edit, fresh)}

    state, answer, _ = run_chat(settings, skills, REQUEST, [
        ("report_task_outcome", WORK), ("read_file", {"path": OWNER}), ("read_file", {"path": CHECK}),
        command, write(FIXED, SOURCE, OWNER), command,
        *(("read_file", {"path": "notes.txt", "start_line": i, "end_line": i}) for i in range(1, 8)),
        complete, verdict(packets)])
    assert state["status"] == "completed", (state["error"], answer)
    assert any(e["type"] == "context_compacted" for e in state["events"])
    assert len(packets) == 1 and "1 of 2" in answer and "2 tests passed" in answer
    pair, = packets[0]["phase_evidence"]
    assert packets[0]["operator_instructions"][-1] == REQUEST
    assert pair["baseline"]["receipt"] == packets[0]["citations"][0]["receipt"]
    assert pair["current"]["receipt"] == packets[0]["citations"][2]["receipt"]
    assert {(r["phase"], r["exit"]) for r in packets[0]["command_outputs"]} == {("baseline", 1), ("current", 0)}
    assert (settings.workspace / CHECK).read_bytes() == TEST.encode()


@pytest.mark.parametrize("register", [False, True])
def test_unregistered_completion_explains_both_routes_and_keeps_receipts(settings, skills, register):
    (settings.workspace / "batch.txt").write_text("Copper")
    prompt = "Read batch.txt and tell me the material."
    refs = []

    def report(messages):
        if not refs:
            refs.append(json.loads(messages[-1]["content"])["receipt"])
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": 1, "receipt": refs[0], "observation": "Copper"}]}

    steps = [("read_file", {"path": "batch.txt"}), report]
    if register:
        steps.extend([("report_task_outcome", {"status": "working", "goal": prompt,
                                                "criteria": ["Read batch.txt."]}), report])
    state, answer, _ = run_chat(settings, skills, prompt, [*steps, "Copper"])
    errors = [e["data"]["error"] for e in state["events"] if e["type"] == "tool_result"
              and e["data"].get("error")]
    assert len(errors) == 1
    assert all(term in errors[0]["message"] for term in ("answer directly", "status=working", "goal", "criteria", "1"))
    assert state["status"] == "completed" and answer == "Copper", answer
