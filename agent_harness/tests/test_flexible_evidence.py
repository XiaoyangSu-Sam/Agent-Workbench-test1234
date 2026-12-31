"""Exercise real result provenance, revision reuse and bounded correction."""
import json
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.compaction import tool_preview
from agent_harness.runtime.feature_delivery import signature
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.runtime.task_recovery import TaskRecovery
from agent_harness.tests.test_coding_preparation import BASE, CANDIDATE, DRIVER, ORIGINAL, PLAN, Fixture
from agent_harness.tests.test_feature_delivery import write
from agent_harness.tests.test_protected_method import stage
from agent_harness.tests.test_runner_values import run


CHECK = [sys.executable, "-B", "-m", "unittest", "-v", "test_diagram.Work.test_measure"]
SCRIPT = """import unittest
from drawing import render

class Work(unittest.TestCase):
    def test_measure(self):
        '''Decorative text'''
        parts = render([9, 4])
        self.assertEqual(parts, '9,4')
        print('width:', parts)
        print('a different result')
    def test_unrelated(self):
        self.assertEqual(1, 1)
        print('9,4')
"""


def fixture(settings):
    fx = Fixture(settings)
    (fx.root / "test_diagram.py").write_text(SCRIPT)
    (fx.root / "probe.py").write_text(DRIVER)
    return fx


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("expected", ["width: 9,4", "9,4"])
def test_verified_output_can_supply_early_or_late_plan(settings, late, expected):
    fx = fixture(settings)
    case = {**BASE, "argv": CHECK, "expected": expected, "source": "value"}
    command = run(fx.root, CHECK)
    if late:
        ref = stage(fx, case, command)
    status = fx.feature.start(**{**PLAN, "protected": [case]})
    if not late:
        assert status["before_edit"] == [case]
        ref = stage(fx, case, command)
        assert command["feature_check"]["matched_source"] == "value"
        assert command["feature_check"]["verdict"] == ["Ran 1 test", "OK"]
    else:
        assert status["before_edit"] == [] and status["verified"][0]["receipt"] == ref
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    stage(fx, case, command := run(fx.root, CHECK))
    assert command["feature_check"]["passed"] and command["feature_check"]["baseline"]["receipt"] == ref
    index = fx.coding.evidence_index()
    assert ref not in index["checks"] and command["feature_check"]["receipt"] in index["checks"]
    assert "candidate verified" in fx.outcome.guidance("Keep the original.", index)
    (fx.root / "inputs.txt").write_text("different input")
    assert not fx.coding.evidence_index()["checks"]
    assert fx.feature.inspect()[2]


@pytest.mark.parametrize("expected,source", [("Decorative text", "value"), ("test_measure", "value"),
                                               ("a different result", "value"), ("width:", "value"),
                                               ("OK", "value"), ("9,4", "verdict"), ("Ran 2 tests", "verdict")])
def test_metadata_unrelated_print_or_wrong_evidence_channel_cannot_pass(settings, expected, source):
    fx = fixture(settings)
    case = {**BASE, "argv": CHECK, "expected": expected, "source": source}
    fx.feature.start(**{**PLAN, "protected": [case]})
    command = run(fx.root, CHECK)
    key = stage(fx, case, command)
    check = command["feature_check"]
    assert not check["passed"] and check["reason"] == "output_mismatch" and check["amendment"]["receipt"] == key
    assert check["values"] == ["9,4"]
    restored = TaskOutcome(fx.outcome.checkpoint())
    hint = restored.guidance("Preserve formatting")
    assert key in hint and "output_mismatch" in hint
    packet = json.loads(tool_preview(json.dumps({"ok": True, "result": command, "receipt": key}), 0))
    assert packet["receipt"] == key and packet["result"]["feature_check"]["passed"] is False
    assert not fx.feature.plan["baseline"]


@pytest.mark.parametrize("late", [True, False])
def test_failed_repeat_cancels_an_earlier_pass_and_never_unlocks_replacement(settings, late):
    fx = fixture(settings)
    if not late:
        fx.feature.start(**PLAN)
    stage(fx, BASE, {"ok": True, "stdout": "7,8", "exit_code": 0})
    key = stage(fx, BASE, {"ok": False, "stdout": "7,8", "exit_code": 1})
    if late:
        assert fx.feature.start(**PLAN)["before_edit"] == [BASE]
    else:
        with pytest.raises(HarnessError):
            fx.feature.start(**{**PLAN, "protected": [{**BASE, "expected": "7"}],
                                "amendment": {"receipt": key, "failed_assumption": "Simpler expectation."}})
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))


def test_independent_failed_matcher_can_be_fixed_without_dropping_passing_obligation(settings):
    fx = fixture(settings)
    wrong = {**BASE, "argv": CHECK, "expected": "missing", "behavior": "Display a width"}
    plan = {**PLAN, "protected": [BASE, wrong]}
    fx.feature.start(**plan)
    fx.baseline()
    key = stage(fx, wrong, run(fx.root, CHECK))
    fixed = {**wrong, "expected": "9,4", "source": "value"}
    response = fx.feature.start(**{**plan, "protected": [BASE, fixed],
                                 "amendment": {"receipt": key, "failed_assumption": "Correct the literal."}})
    assert response["before_edit"] == [fixed]
    assert signature(BASE) in fx.feature.plan["baseline"]
    assert signature(fixed) not in fx.feature.plan["baseline"]
    stage(fx, fixed, run(fx.root, CHECK))
    assert len(fx.feature.plan["baseline"]) == 2


def test_command_failure_allows_bounded_new_revisions_only():
    recovery = TaskRecovery()
    args = {"argv": CHECK}
    for rev in ("a", "b", "c", "d"):
        recovery.check_retry("run_command", args, "execute", workspace_revision=rev)
        recovery.record("run_command", args, "execute", {"ok": True, "result": {"ok": False, "exit_code": 1}},
                        workspace_revision=rev)
        recovery.record("run_command", {"argv": ["other"]}, "execute", {"ok": True, "result": {"ok": True}})
        with pytest.raises(HarnessError):
            recovery.check_retry("run_command", args, "execute", workspace_revision=rev)
    with pytest.raises(HarnessError, match="four revisions"):
        recovery.check_retry("run_command", args, "execute", workspace_revision="e")


def test_standalone_echo_cannot_borrow_a_real_assertion_or_another_print(settings):
    fx = fixture(settings)
    for line in ("assert render([9, 4]) == '9,4'", "print(render([9, 4]))"):
        (fx.root / "probe.py").write_text("from drawing import render\n" + line + "\nprint('unrelated')\n")
        assert not fx.feature.trial(BASE["argv"], "drawing.py")


def test_unittest_does_not_collect_free_functions_as_verdict_evidence(settings):
    fx = fixture(settings)
    code = ("import unittest\nfrom drawing import render\ndef test_result(): assert render([9]) == '9'\n"
            "class Other(unittest.TestCase):\n    def test_sanity(self): self.assertTrue(True)\n")
    (fx.root / "test_diagram.py").write_text(code)
    argv = [*CHECK[:-1], "test_diagram"]
    assert run(fx.root, argv)["ok"] and not fx.feature.trial(argv, "drawing.py")


def test_incomplete_report_identifies_gaps_and_preserves_receipt_status():
    outcome = TaskOutcome()
    outcome.report("working", goal="Inspect two files", criteria=["First", "Second"])
    ref = outcome.observe("read_file", {}, {"ok": False})
    error = outcome.report_feedback({"evidence": [{"criterion": 2, "receipt": ref}]}, {})
    assert error["missing_criteria"] == [1] and error["unusable_receipts"] == [ref]
    assert error["evidence_limit"] == 12 and outcome.receipts[ref]["status"] == "failed"
