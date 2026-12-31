"""Model notes cannot assign or waive a required implementation path."""
import sys
from pathlib import Path

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.coding_evidence import CodingEvidence
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_delivery_evidence import measure, report
from agent_harness.tests.test_feature_delivery import verdict, write
from agent_harness.tests.test_task_recovery import run_chat


GOAL = "Fix junction.py. Run the tests."
CRITERIA = ["Fix junction.py.", "Run the tests."]
DRAFT = ["traffic gate", "permits", "test_traffic.py", "stale.py"]


def working(targets):
    return {"status": "working", "goal": GOAL, "criteria": CRITERIA, "targets": targets}


def test_a_revised_draft_leaves_the_real_trial_and_review_intact(settings, skills):
    original = "def permits(seconds):\n    return seconds > 10\n"
    repaired = original.replace(">", ">=")
    root = settings.workspace
    (root / "junction.py").write_bytes(original.encode())
    checks = ("import unittest\nfrom junction import permits\nclass Signals(unittest.TestCase):\n"
              "    def test_threshold(self): self.assertTrue(permits(10))\n")
    (root / "test_traffic.py").write_bytes(checks.encode())
    command = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", "test_traffic.py"]})
    packets = []
    state, answer, _ = run_chat(settings, skills, GOAL, [
        ("report_task_outcome", working(DRAFT)), ("read_file", {"path": "junction.py"}),
        ("read_file", {"path": "test_traffic.py"}), command,
        ("report_task_outcome", working(["junction.py"])), write(repaired, original, "junction.py"), command,
        report((1, -2, "Fixed junction.py."), (2, -1, "1 test passed.")), verdict(packets),
        "Fixed the threshold. 1 test passed."])
    assert state["status"] == "completed", answer
    assert len(packets) == 1 and packets[0]["scope"]["owner"] == "junction.py"
    rows = [event["data"] for event in state["events"] if event["type"] == "tool_result"]
    assert [r["result"]["exit_code"] for r in rows if r["name"] == "run_command"] == [1, 0]
    assert (root / "junction.py").read_bytes() == repaired.encode()
    assert (root / "test_traffic.py").read_bytes() == checks.encode()
    assert not (root / "stale.py").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_checkpoint_retains_the_bound_plan_and_operator_requirements(legacy):
    task = TaskOutcome()
    task.report(**working(DRAFT))
    task.feature = {"targets": ["linked.py"]}
    task.targets = ["linked.py"]
    saved = task.checkpoint()
    if legacy:
        saved.pop("draft_targets")
        saved["targets"] = [*DRAFT, "linked.py"]
    resumed = TaskOutcome(saved)
    assert resumed.targets == ["linked.py"] and resumed.draft_targets == DRAFT
    resumed.report(**working([]))
    assert resumed.targets == ["linked.py"] and not resumed.draft_targets
    with pytest.raises(HarnessError, match="cannot drop"):
        resumed.report("working", goal=GOAL, criteria=CRITERIA[:1], targets=[])
    coding = CodingEvidence(None, "Fix junction.py and timing.py. Run the tests.", resumed, ["edit_file"])
    coding.retained = lambda: {Path("junction.py"): "current"}
    message = coding.problem("Done.")
    assert "linked.py" in message and "timing.py" in message
    coding.retained = lambda: {Path(p): "current" for p in ("junction.py", "timing.py", "linked.py")}
    assert "passing test" in coding.problem("Done.")


def test_verification_objects_do_not_create_an_edit_obligation():
    task = TaskOutcome()
    result = task.report("working", goal="Run the tests.", criteria=["Run the tests."], targets=DRAFT)
    assert result["targets"] == [] and result["draft_targets"] == DRAFT
    coding = CodingEvidence(None, "Run the tests.", task, ["edit_file"])
    assert "passing test" in coding.problem("All tests passed.")


@pytest.mark.parametrize("selector", ["discover", "test_lamps.py"])
def test_a_partial_baseline_is_diagnostic_only(settings, selector):
    fx = Fixture(settings, "Run the tests.")
    path = fx.root / "test_lamps.py"
    cases = ("import unittest\nclass Lamps(unittest.TestCase):\n"
             "    def test_a(self): self.assertEqual(3, 3)\n"
             "    def test_b(self): self.assertEqual(4, 4)\n")
    path.write_text(cases.replace("(4, 4)", "(4, 7)"))
    cmd = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", selector]})
    old = measure(fx, cmd)
    earlier = "Before editing, 1 of 2 tests passed and the other failed. "
    now = "The rerun ran 2 tests and all passed."
    assert fx.coding.problem(earlier + now)
    path.write_text(cases)
    fresh = measure(fx, cmd)
    assert not fx.coding.problem(earlier + now)
    assert fx.coding.problem(earlier + "The rerun ran 7 tests and all passed.")
    assert fx.coding.problem("1 of 2 tests passed. " + now)
    assert fx.coding.problem(earlier.replace("1 of 2", "1 of 5") + now)
    assert fx.coding.problem(earlier.replace("1 of 2", "0 of 2") + now)
    assert fx.coding.problem(now, [{"criterion": 1, "receipt": old, "observation": earlier}])
    fx.outcome.receipts[old]["historical"] = True
    assert fx.coding.problem(earlier + now)
    assert fx.outcome.receipts[fresh]["test"]["passed"] == 2
