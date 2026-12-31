"""Free-form before and after observations use the actual runner receipts."""
import sys

import pytest

from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_delivery_evidence import measure
from agent_harness.tests.test_feature_delivery import verdict, write
from agent_harness.tests.test_task_recovery import run_chat


SOURCE = "def seconds(minutes):\n    return minutes * 30\n"
FIX = SOURCE.replace("30", "60")
TESTS = """import unittest
from dial import seconds
class Duration(unittest.TestCase):
    def test_start(self): self.assertEqual(seconds(0), 0)
    def test_minute(self): self.assertEqual(seconds(1), 60)
    def test_hour(self): self.assertEqual(seconds(60), 3600)
    def test_fraction(self): self.assertEqual(seconds(0.5), 30)
"""
REQUEST = "Fix the conversion in dial.py and run the tests. Report the two results."
COMMAND = [sys.executable, "-B", "-m", "unittest", "test_dial.py"]


def results(settings, flags, *, parallel_selection=False):
    fx = Fixture(settings, REQUEST)
    (fx.root / "dial.py").write_text(SOURCE, encoding="utf-8", newline="\n")
    (fx.root / "test_dial.py").write_text(TESTS, encoding="utf-8", newline="\n")
    fx.invoke(("read_file", {"path": "dial.py"}))
    fx.invoke(("read_file", {"path": "test_dial.py"}))
    fx.feature.start("dial.py", ["dial.py"], "isolated", "Checks one conversion.",
                     {"argv": COMMAND, "behavior": "Measure durations.", "expected": "OK"}, [])
    old = measure(fx, ("run_command", {"argv": COMMAND}))
    discovery = ("run_command", {"argv": [*COMMAND[:-1], "discover"]})
    if parallel_selection:
        measure(fx, discovery)
    fx.invoke(write(FIX, SOURCE, "dial.py"))
    now = measure(fx, ("run_command", {"argv": [*COMMAND, *flags]}))
    if parallel_selection:
        measure(fx, discovery)
    pair = fx.coding.phase_evidence()[0]
    assert len(fx.coding.phase_evidence()) == 1 + int(parallel_selection)
    assert pair["baseline"]["passed"] == 1 and pair["current"]["passed"] == 4
    return fx, old, now


@pytest.mark.parametrize("flags", [[], ["-q"]])
def test_direct_comparison_uses_measured_phases(settings, flags):
    fx, old, now = results(settings, flags)
    reports = [
        "Before: 1/4 tests passed. After: all 4 tests passed.",
        f"Before, unittest test_dial.py ran 4 tests: 1 passed and 3 failed (receipt {old}). "
        f"After the edit, the same command ran 4 tests and all 4 passed (receipt {now}).",
        "Before, unittest test_dial.py ran 4 tests: 1 passed, 3 failed. The rerun had 4 passed.",
        f"First run ({old}) — 1 passed. Rerun ({now}) — 4 passed.",
        f"4 passed (receipt {now}). 1 passed (receipt {old}).",
        f"Current: 4 passed (receipt {now}). Baseline: 1 passed (receipt {old}).",
    ]
    failures = {message: gap for message in reports if (gap := fx.coding.problem(message))}
    assert not failures, failures
    invalid = [
        "Before: 1/4 tests passed. After: all 3 tests passed.",
        "Baseline: 2/4 tests passed. Now 4 passed.",
        "Before: 1/7 tests passed. 4 passed.",
        "Before: 4 tests passed. 1 passed.",
        "Before: 1 passed. 1 passed.",
        "1/4 tests passed.",
        "Before: pytest ran 4 tests, 1 passed. The rerun had 4 passed.",
        "Before: unittest test_other.py ran 4 tests, 1 passed. The rerun had 4 passed.",
        f"Before, 1 passed and 3 failed (receipt {now}). All 4 passed (receipt {old}).",
        f"Before, 1 passed and 3 failed (receipt {old}). All 1 passed (receipt {now}).",
        f"Before, 1 passed and 3 failed (receipt {old}). All 4 passed (receipt {old}).",
        f"4 passed (receipt {old}). 1 passed (receipt {now}).",
        f"Baseline: 4 passed (receipt {now}). Current: 1 passed (receipt {old}).",
        f"Current: 4 passed (receipt {now}). Current: 1 passed (receipt {old}).",
        f"Before: 1 passed, 3 failed, 1 skipped. Current: 4 passed ({now}).",
        f"Baseline: 1 passed, errors=3 ({old}). After: 4 passed.",
        f"Before: 1 passed (receipt deadbeefdead). Current: 4 passed ({now}).",
        f"Before: 1 passed ({old}). Current: 4 passed (receipt deadbeefdead).",
        f"Before: 1 passed ({old}). Current: passed=3 ({now}).",
        f"Before: 1 passed ({old}). Current: 4 passed, 1 error ({now}).",
    ]
    assert not [message for message in invalid if not fx.coding.problem(message)]
    hint = fx.coding.problem(invalid[0])
    assert old in hint and now in hint and "1/4" in hint and "4 passed" in hint
    # The default current phase cannot borrow the failed baseline value.
    assert fx.coding.problem("", [{"criterion": 1, "receipt": now, "observation": "Before: 1/4 tests passed."}])
    fx.outcome.receipts[old]["historical"] = True
    assert fx.coding.problem(reports[0]) and fx.coding.problem(reports[1])
    assert fx.coding.problem("Before: 4/4 tests passed. All 4 tests passed.")
    fx.outcome.receipts[old]["historical"] = False
    (fx.root / "dial.py").write_bytes(SOURCE.encode())
    assert fx.coding.problem(reports[0]) and fx.coding.problem(reports[1])


def test_direct_repair_can_correct_the_numbers_without_repeating_the_commands(settings, skills):
    root = settings.workspace
    (root / "dial.py").write_bytes(SOURCE.encode())
    (root / "test_dial.py").write_bytes(TESTS.encode())
    packets = []
    final = "**Baseline:** 1/4 tests passed. The corrected run had all 4 tests passed."
    state, answer, calls = run_chat(settings, skills, REQUEST, [
        ("read_file", {"path": "dial.py"}), ("read_file", {"path": "test_dial.py"}),
        ("run_command", {"argv": COMMAND}), write(FIX, SOURCE, "dial.py"),
        ("run_command", {"argv": [*COMMAND, "-q"]}),
        "Before: 1/4 tests passed. The rerun had 3 passed.", final, verdict(packets)])
    assert state["status"] == "completed" and answer.startswith(final), (state["error"], answer)
    packet, = packets
    assert packet["proposed_answer"] == final
    pair, = packet["phase_evidence"]
    assert all(pair[p]["receipt"] in calls[-2] for p in ("baseline", "current"))
    assert "Test count mismatch" in calls[-2]
    assert sum(e["type"] == "tool_result" and e["data"]["name"] == "run_command" for e in state["events"]) == 2


def test_attribution_uses_the_measured_pair_and_independent_phase_anchors(settings):
    fx, old, fresh = results(settings, ["-q"])
    comparisons = [
        "First measurement — 1/4 tests passed. Following the edit — 4/4 tests passed.",
        "On the untouched checkout 1 of 4 tests passed, 3 failed. The repair yielded 4 of 4 tests passed.",
        "The earlier run had 1/4 tests passed; 3 failed. The latest had 4/4 tests passed; 0 failed.",
        "起初 1/4 项测试通过，3 项测试失败。修改后 4/4 项测试通过。",
        f"Earlier execution: 1/4 tests passed. The new revision: 4/4 tests passed ({fresh}).",
    ]
    for message in comparisons:
        assert not fx.coding.problem(message), message
        for wrong in (message.replace("4/4", "3/4").replace("4 of 4", "3 of 4"),
                      message.replace("4/4", "pytest 4/4").replace("4 of 4", "pytest 4 of 4")):
            assert fx.coding.problem(wrong), wrong
    for message in ["Initially 1/4 tests passed and 3 tests failed, then 4/4 tests passed and 0 failed.",
                    "Initially 1/4 tests passed. Another measurement had 4/4 tests passed.",
                    "The latest run had 1/4 tests passed. The earlier run had 4/4 tests passed.",
                    "The original had 1/4 tests passed. The original had 4/4 tests passed.",
                    "Current: 1/4 tests passed. Current: 4/4 tests passed.",
                    "The edited version had 1/4 tests passed. The original had 4/4 tests passed."]:
        gap = fx.coding.problem(message)
        assert old in gap and fresh in gap and "phase=baseline" in gap, (message, gap)
    assert not fx.coding.problem(f"The initial run ({old}) had 1/4 tests passed and 3 failed. "
                                 f"The rerun ({fresh}) had 4/4 tests passed and 0 failed.")
    for text in [
        "1/4 tests passed.",
        "First, 4/4 tests passed. Later, 1/4 tests passed.",
        "Initial 1/4 tests passed. Last run 3/4 tests passed.",
        "Initial 1/4 tests passed. Last run 4/5 tests passed.",
        "Initial 1/4 tests passed. Last run 4/4 tests passed. Another run 1/4 tests passed.",
        "Initial 1/4 tests passed. Last run pytest 4/4 tests passed.",
        f"Initial 1/4 tests passed ({fresh}). Last run 4/4 tests passed ({old}).",
    ]:
        assert fx.coding.problem(text), text
    fx.outcome.receipts[old]["historical"] = True
    assert fx.coding.problem(comparisons[0])


def test_failed_tally_must_match_the_observed_outcome(settings):
    fx, old, fresh = results(settings, [])
    for text in [
        f"Baseline: 1 passed and 2 failed ({old}). Final: 4 passed ({fresh}).",
        "Before, 1 of 4 tests passed, 4 failures. The rerun had 4 passed.",
        "Before: 1/4 tests passed and 0 tests failed. Current: 4/4 tests passed.",
        "Baseline: 1 passed, failures=1. The rerun had 4 passed.",
        "Before: 1/4 tests passed. On the rerun 4/4 tests passed and 1 failed.",
        "Initial 1/4 tests passed and 2 failed. Last run 4/4 tests passed.",
        "起初 1/4 项测试通过，2 项测试失败。修改后 4/4 项测试通过。",
    ]:
        issue = fx.coding.problem(text)
        assert issue and old in issue and fresh in issue and "3 failed" in issue, (text, issue)
    edits = [k for k, row in fx.outcome.receipts.items() if row.get("edits")]
    fx.outcome.report("working", goal=REQUEST, criteria=["Run the tests.", "Fix dial.py.", "Repeat the tests."])
    rows = [{"criterion": 1, "receipt": old, "phase": "baseline", "observation": "1 passed and 3 failed."},
            {"criterion": 2, "receipt": edits[-1], "observation": "Fixed dial.py."},
            {"criterion": 3, "receipt": fresh, "observation": "4 passed, 0 failed."}]
    assert not fx.coding.problem("", rows)
    for idx, text in [(0, "1 passed, 1 failed."), (0, "1 passed, 3/6 failed."), (2, "4 passed, 2 failed.")]:
        invalid = list(rows)
        invalid[idx] = {**rows[idx], "observation": text}
        assert fx.coding.problem("", invalid), text


def test_ratios_cannot_choose_between_different_runs_with_the_same_counts(settings):
    fx, old, fresh = results(settings, [], parallel_selection=True)
    first = "The starting result was 1/4 tests passed."
    current = "The updated result was 4/4 tests passed."
    issue = fx.coding.problem(first + " " + current)
    assert old in issue and fresh in issue and "receipt" in issue
    assert fx.coding.problem(first + f" The focused rerun had 4/4 tests passed ({fresh}).")
    assert not fx.coding.problem(f"Focused run ({old}): 1/4 tests passed. Focused rerun ({fresh}): 4/4 tests passed.")
    assert fx.coding.problem("Focused run: 1/4 tests passed. The full suite had 4/4 tests passed.")
    discovery = fx.coding.phase_evidence()[1]
    other = discovery["current"]["receipt"]
    assert fx.coding.problem(f"Original: 1/4 tests passed ({old}). Current: 4/4 tests passed ({other}).")
    assert fx.coding.problem("Baseline focused run: 1/4 tests passed. Current full suite: 4/4 tests passed.")
    assert fx.coding.problem("Baseline: 1/4 tests passed. Current: 4/4 tests passed.")
    assert not fx.coding.problem(f"Current full suite: 4/4 tests passed ({other}). "
                                 f"Original full suite: 1/4 tests passed ({discovery['baseline']['receipt']}).")
    fx.coding.request = REQUEST + " Run the 3 failed tests again."
    assert not fx.coding.problem("The full suite had 4/4 tests passed.")


def test_feature_evidence_without_draft_binds_current_changes(settings):
    fx, old, fresh = results(settings, [])
    edit = next(k for k, row in fx.outcome.receipts.items() if "dial.py" in row.get("edits", {}))
    assert not fx.outcome.criteria and fx.outcome.feature
    rows = [{"criterion": 1, "receipt": edit, "observation": "Fixed dial.py."},
            {"criterion": 2, "receipt": fresh, "observation": "4 tests passed."}]
    assert not fx.coding.problem("", rows)
    assert fx.coding.problem("", rows[1:])
    assert fx.coding.problem("", [{**rows[0], "receipt": fresh}, rows[1]])


def test_feedback_uses_run_pairs_even_when_behavior_checks_share_the_receipts(settings):
    fx, _, _ = results(settings, [], parallel_selection=True)
    pairs = fx.coding.phase_evidence()
    for pair in pairs:
        key = pair["current"]["receipt"]
        row = fx.outcome.receipts[key]
        row["check"] = {"phase": "candidate", "revision": row["test"]["revision"], "passed": True}
        fx.outcome.feature["observations"][key] = {"receipt": key, "passed": True}
    issue = fx.coding.problem("Baseline: 1 error (receipt ffffffffffff). Current: 4 tests passed.")
    assert issue and all(pair["current"]["receipt"] in issue for pair in pairs)
