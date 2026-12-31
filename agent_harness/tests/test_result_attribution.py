"""Result clauses must agree with a single observed run, including partial success."""
import asyncio
import sys

import pytest

from agent_harness.runtime.coding_evidence import annotate
from agent_harness.tests.test_coding_preparation import Fixture, create
from agent_harness.tests.test_delivery_evidence import evidence, measure
from agent_harness.tests.test_feature_delivery import write
from agent_harness.tests.test_runner_values import run


CHECKS = """import unittest

class Atlas(unittest.TestCase):
    def test_west(self): self.assertLess(-30, 0)
    def test_east(self): self.assertGreater(70, 0)
    @unittest.skip('offline')
    def test_north(self): self.assertTrue(False)
"""


@pytest.mark.parametrize("runner", ["unittest", "pytest"])
def test_partial_run_records_skips_and_distinguishes_errors(settings, runner, monkeypatch):
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")
    fx = Fixture(settings, "Run the tests and report the results.")
    (fx.root / "test_atlas.py").write_bytes(CHECKS.encode())
    flags = ["-p", "no:cacheprovider"] if runner == "pytest" else []
    ref = measure(fx, ("run_command", {"argv": [sys.executable, "-B", "-m", runner, *flags, "test_atlas.py"]}))
    fx.outcome.report("working", goal=fx.coding.request, criteria=["Run the tests."])
    for correct in ["2 tests passed, 1 skipped, 0 errors.", "Ran 3 tests. Passed: 2, skipped=1.",
                    f"{runner} 2/3 passed and 1 was skipped ({ref})."]:
        assert not fx.coding.problem(correct), correct
        assert not fx.coding.problem("", [evidence(ref, correct)]), correct
    for invalid in ["2 passed, 0 skipped.", "2/2 tests passed.", "All 3 passed.",
                    "All tests passed.", "Tests all passed.", "All 2 tests passed.",
                    "2 passed, no tests were skipped.", "2 passed, no test was skipped.",
                    "2 passed, errors=1.", "2 passed, 2 tests were skipped.", "Passed: 3, skipped: 1.",
                    "Ran 4 tests, 2 passed.", "2 passed, no skips.", "2 passed, 1/4 skipped.",
                    "Tests passed (receipt aaaaaaaaaaaa).", "2 passed (receipt 111111111111)."]:
        assert fx.coding.problem(invalid), invalid
        assert fx.coding.problem("", [evidence(ref, invalid)]), invalid


def test_command_details_and_counts_cannot_be_borrowed_from_a_second_run(settings):
    fx = Fixture(settings, "Run the tests.")
    (fx.root / "test_atlas.py").write_bytes(CHECKS.split("    @")[0].encode())
    base = [sys.executable, "-B", "-m", "unittest"]
    full = measure(fx, ("run_command", {"argv": [*base, "discover"]}))
    one = measure(fx, ("run_command", {"argv": [*base, "test_atlas.Atlas.test_west"]}))
    for claim in [f"unittest discover -v: 2 passed ({full}).", f"Focused check: 1 passed ({one}).",
                  "All tests passed.", "2 passed, no tests were skipped.",
                  "The original defect is resolved and 2 tests passed.",
                  "I skipped 6 invalid coordinates. 2 tests passed.",
                  "Checked 19 rows, fixed 2 errors in the input. The suite had 2 passed."]:
        assert not fx.coding.problem(claim), claim
    for claim in [f"unittest discover -s elsewhere: 2 passed ({full}).",
                  f"unittest discover -p 'else*.py': 2 passed ({full}).",
                  f"unittest test_atlas.py: 1 passed ({one}).", f"1 passed and 1 skipped ({one}).",
                  f"2 passed, 1 error ({full}).", f"2 passed ({full}, aaaaaaaaaaaa).",
                  f"unittest discover: 1 passed ({one}).", "2 passed, errors: 3.",
                  "Tests passed (receipt deadbeefdead)."]:
        assert fx.coding.problem(claim), claim


def _checked_run(fx, argv):
    async def execute():
        return run(fx.root, argv)

    args = {"argv": argv}
    result = asyncio.run(fx.changes.observe("run_command", args, execute))
    key = fx.outcome.observe("run_command", args, {"ok": True, "result": result})
    annotate(fx.outcome.receipts[key], fx.changes, "run_command", args, result)
    fx.feature.observe(args, result, key)
    assert fx.outcome.receipts[key]["check"]["passed"], result
    return key


def test_measured_class_is_reportable_alongside_the_covering_run(settings):
    fx = Fixture(settings, "Add a reverse mode to compass.py. Preserve default behavior. Run the tests.")
    original = "def heading(angle):\n    return angle % 360\n"
    updated = "def heading(angle, reverse=False):\n    return (-angle if reverse else angle) % 360\n"
    base = [sys.executable, "-B", "-m", "unittest"]
    selected = [*base, "test_compass.Rotation"]
    full = [*base, "discover"]
    (fx.root / "compass.py").write_bytes(original.encode())
    (fx.root / "test_compass.py").write_bytes(b"""import unittest
from compass import heading
class Rotation(unittest.TestCase):
    def test_zero(self): self.assertEqual(heading(0), 0)
    def test_positive(self): self.assertEqual(heading(70), 70)
    def test_negative(self): self.assertEqual(heading(-30), 330)
""")
    fx.invoke(("read_file", {"path": "compass.py"}))
    fx.feature.start("compass.py", ["compass.py"], "shared", "Check both directions.",
                     {"argv": full, "behavior": "Check direction modes.", "expected": "OK"},
                     [{"argv": selected, "behavior": "Keep default bearings.", "expected": "OK"}])
    prior = _checked_run(fx, selected)
    fx.invoke(write(updated, original, "compass.py"))
    edit = next(k for k, v in fx.outcome.receipts.items() if v.get("edits"))
    fx.invoke(create("test_reverse.py", """import unittest
from compass import heading
class Backwards(unittest.TestCase):
    def test_positive(self): self.assertEqual(heading(70, reverse=True), 290)
    def test_negative(self): self.assertEqual(heading(-30, reverse=True), 30)
"""))
    focused = _checked_run(fx, selected)
    # A truthful subset on its own still cannot prove the added option.
    class_claim = "unittest test_compass.Rotation: 3 passed."
    suite_claim = "unittest discover: 5 passed."
    assert fx.coding.problem(class_claim)
    suite = _checked_run(fx, full)
    assert not fx.coding.problem(suite_claim)
    reports = [class_claim + " " + suite_claim,
               f"{suite_claim} Original tests: 3 passed (receipt {focused}).",
               "All 5 tests passed, including the 3 original tests.",
               "All 5 tests passed, including test_compass.Rotation.",
               "The original 3 tests passed. The full suite had 5 passed.",
               f"Before: {class_claim} After: {class_claim} {suite_claim}",
               f"Current: 3 passed ({focused}). Before: 3 passed ({prior}). {suite_claim}"]
    rejected = {claim: issue for claim in reports if (issue := fx.coding.problem(claim))}
    assert not rejected, rejected
    observations = [evidence(edit, "Updated compass.py."), evidence(suite, suite_claim),
                    evidence(focused, class_claim)]
    assert not fx.coding.problem(reports[0], observations)
    assert fx.coding.problem(reports[0], observations[:-1])
    assert fx.coding.problem(reports[0], observations[:1] + observations[2:])
    for invalid in ["unittest test_compass.Rotation: 5 passed. unittest discover: 3 passed.",
                    f"unittest discover: 5 passed ({focused}).",
                    f"unittest test_compass.Rotation: 3 passed ({prior}).",
                    f"Current: 3 passed ({prior}). Before: 3 passed ({focused}).",
                    f"Before: {class_claim} After: {suite_claim}",
                    f"Before: 2 passed ({prior}). Current: 3 passed ({focused}).",
                    "unittest test_compass.Other: 3 passed.",
                    "All 5 tests passed, including the 4 original tests."]:
        gap = fx.coding.problem(invalid)
        assert "3 passed" in gap and "5 passed" in gap and focused in gap and suite in gap, (invalid, gap)
    fx.outcome.receipts[prior]["historical"] = True
    assert fx.coding.problem(reports[-1]) and not fx.coding.problem(reports[0])
    fx.outcome.receipts[focused]["historical"] = True
    assert fx.coding.problem(class_claim) and not fx.coding.problem(suite_claim)


def test_comparison_heading_does_not_assign_either_result(settings):
    from agent_harness.tests.test_phase_evidence import exercise

    fx, _, _, _ = exercise(settings)
    heading = "The checks cover before and after: "
    assert not fx.coding.problem(heading + "before, 1 of 2 passed. After, all 2 passed.")
    assert not fx.coding.problem("Before 1 failed, now 2 passed.")
    assert not fx.coding.problem("Before 1 failed, now all tests passed.")
    assert fx.coding.problem("Before 2 failed, now 2 passed.")
    assert fx.coding.problem("Before 1 failed, now 1 passed.")
    assert fx.coding.problem("Before all tests passed, now 2 passed.")
    assert fx.coding.problem(heading + "before, 2 of 2 passed. After, only 1 passed.")
    assert fx.coding.problem(heading + "current, 1 of 2 passed. After, all 2 passed.")


def test_extended_discovery_uses_the_verified_members_and_both_denominators(settings):
    from agent_harness.tests.test_feature_routes import ACTUAL, DISCOVER, EXTENDED, OLD, discovery_trial
    from agent_harness.tests.test_feature_routes import measure as check

    fx, first, _ = discovery_trial(settings)
    fx.invoke(write(EXTENDED, OLD, "duration.py"))
    check(fx, ACTUAL)
    last, result = check(fx, DISCOVER)
    assert result["feature_check"]["includes_original_selection"]
    before = f"Before: 1/1 tests passed ({first})."
    after = f"After: 2/2 tests passed ({last})."
    assert not fx.coding.problem(before + " " + after)
    assert not fx.coding.problem(after + " " + before)
    for invalid in [before.replace("1/1", "1/2") + " " + after,
                    before + " " + after.replace("2/2", "2/1"),
                    before.replace(first, last) + " " + after.replace(last, first)]:
        gap = fx.coding.problem(invalid)
        assert f"baseline {first} 1/1" in gap and f"current {last} 2 passed" in gap
    # A stored success flag cannot excuse a changed method identity.
    current = fx.outcome.receipts[last]
    current["test_command"]["selection"] = current["test"]["paths"] = [
        "test_unrelated.py::Other::test_x", "test_rounding.py::Extra::test_y"]
    assert fx.coding.problem(before + " " + after)
