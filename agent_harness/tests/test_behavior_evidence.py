"""A live product check, a passing suite and an earlier baseline are different facts."""
import sys

from agent_harness.runtime.coding_evidence import superseded_tests
from agent_harness.runtime.progress import Progress

from agent_harness.tests.test_coding_preparation import BASE, CANDIDATE, DRIVER, FLIP, ORIGINAL, PLAN, Fixture
from agent_harness.tests.test_feature_delivery import prepare, run, verdict, write
from agent_harness.tests.test_protected_method import stage
from agent_harness.tests.test_runner_values import run as execute
from agent_harness.tests.test_task_recovery import run_chat


def test_one_user_exercise_is_enough_for_an_isolated_change(settings, skills):
    packets = []
    before = "print('winter')\n"
    after = "import sys\nprint(sys.argv[1].upper())\n"
    check = {"behavior": "Uppercase the season", "argv": [sys.executable, "-B", "season.py", "spring"],
             "expected": "SPRING"}
    result, reply, _ = run_chat(settings, skills, "Implement a CLI feature in season.py to uppercase its input.", [
        *prepare(settings, path="season.py", scenario=check, old=before),
        write(after, before, "season.py"), run(check), "I tested the feature with spring and got SPRING.",
        verdict(packets)])
    assert result["status"] == "completed", (reply, result["error"])
    assert len(packets) == 1 and not packets[0]["tests"]
    assert packets[0]["observations"][0]["actual"] == "SPRING"
    assert len([e for e in result["events"] if e["type"] == "tool_started" and
                e["data"]["name"] == "run_command"]) == 1


def test_behavior_claim_needs_current_checked_output_and_cannot_imply_suite_success(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER)
    fx.feature.start(**PLAN)
    stage(fx, BASE, execute(fx.root, BASE["argv"]))
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    claim = "I ran a focused check."
    assert fx.coding.problem(claim)
    stage(fx, FLIP, {"ok": True, "exit_code": 0, "stdout": ""})
    assert fx.coding.problem(claim)
    stage(fx, FLIP, execute(fx.root, FLIP["argv"]))
    stage(fx, BASE, execute(fx.root, BASE["argv"]))
    assert not fx.feature.inspect()[2]
    assert not fx.coding.problem(claim)
    for text in ("The tests passed.", "Ran the regression suite.", "2 passed", "I ran unittest."):
        assert fx.coding.problem(text), text
    fx.outcome.criteria = ["Run the project tests."]
    assert fx.coding.problem(claim)
    fx.outcome.criteria = []
    (fx.root / "drawing.py").write_bytes(ORIGINAL.encode())
    assert fx.coding.problem(claim)


def test_plan_variants_do_not_reset_repeats_or_erase_other_obstacles():
    state = Progress("Check the release notes.", [])
    observation = {"ok": True, "result": {"files": ["guide.md"]}}
    state.observe("list_files", {}, observation)
    state.observe("run_command", {}, {"ok": True, "result": {"exit_code": 9, "ok": False}})
    for n in range(3):
        state.observe("list_files", {}, observation)
        state.observe("plan_feature", {"reason": str(n)}, {"ok": True, "result": {}})
    assert state.stale == 3 and "exit code 9" in state.obstacle.lower()
    assert "current receipts" in state.guidance()


def test_failed_selection_invalidates_matching_and_enclosing_checks_only():
    path = "test_report.py::Report"
    receipts = {
        key: {"test": {"paths": [selected], "revision": revision}} for key, selected, revision in (
            ("file", "test_report.py", "current"), ("class", path, "current"),
            ("failed", path + "::test_size", "current"), ("sibling", path + "::test_title", "current"),
            ("unrelated", "test_other.py", "current"), ("other_revision", path, "earlier"))}
    receipts["rerun"] = {"failed_tests": [path + "::test_size"], "failed_revision": "current"}
    assert superseded_tests(receipts) == {"file", "class", "failed"}
