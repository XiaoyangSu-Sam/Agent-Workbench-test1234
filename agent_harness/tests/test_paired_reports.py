"""One measured outcome may apply to two independently verified revisions."""
import sys

from agent_harness.tests.test_coding_preparation import Fixture, create
from agent_harness.tests.test_delivery_evidence import measure
from agent_harness.tests.test_feature_delivery import write
from agent_harness.tests.test_result_attribution import _checked_run


RUNNER = [sys.executable, "-B", "-m", "unittest"]
ORIGINAL = "def width(panels):\n    return 8 * panels\n"
UPDATED = "def width(panels, framed=False):\n    return 8 * panels + (2 if framed else 0)\n"
PLAIN = """import unittest
from panels import width
class Plain(unittest.TestCase):
    def test_zero(self): self.assertEqual(width(0), 0)
    def test_one(self): self.assertEqual(width(1), 8)
    def test_two(self): self.assertEqual(width(2), 16)
    def test_many(self): self.assertEqual(width(11), 88)
"""
FRAMED = """import unittest
from panels import width
class Framed(unittest.TestCase):
    def test_one(self): self.assertEqual(width(1, framed=True), 10)
    def test_two(self): self.assertEqual(width(2, framed=True), 18)
    def test_many(self): self.assertEqual(width(11, framed=True), 90)
"""


def test_one_count_needs_the_same_complete_check_on_both_revisions(settings):
    fx = Fixture(settings, "Add optional framing to panels.py. Keep default widths. Run the tests.")
    (fx.root / "panels.py").write_bytes(ORIGINAL.encode())
    (fx.root / "test_panels.py").write_bytes(PLAIN.encode())
    fx.invoke(("read_file", {"path": "panels.py"}))
    plain, full = [*RUNNER, "test_panels.Plain"], [*RUNNER, "discover"]
    fx.feature.start("panels.py", ["panels.py"], "shared", "Check both width modes.",
                     {"argv": full, "behavior": "Check the frame.", "expected": "OK"},
                     [{"argv": plain, "behavior": "Preserve unframed widths.", "expected": "OK"}])
    first = _checked_run(fx, plain)
    fx.invoke(write(UPDATED, ORIGINAL, "panels.py"))
    fx.invoke(create("test_frame.py", FRAMED))
    extra = measure(fx, ("run_command", {"argv": [*RUNNER, "test_frame.Framed"]}))
    suite = _checked_run(fx, full)
    summary = "`python -m unittest discover` passed all 7 tests (exit 0). "
    shared = "The original 4 width tests passed before and after the edit."
    assert not fx.coding.problem(summary)
    assert fx.coding.problem(summary + shared)
    last = _checked_run(fx, plain)
    assert not fx.coding.problem(summary + shared)
    for contradiction in ["1 check failed", "1 check was skipped", "1 check errored",
                          "ran 8 checks", "5 checks passed"]:
        assert fx.coding.problem(f"4 tests passed before and after, {contradiction}."), contradiction
    for valid in ["Before and after the edit, 4 tests passed.",
                  "The 4/4 tests passed both before and after.",
                  "4 checks passed before and after.",
                  "4 passed on the original and current test runs.",
                  "4 checks passed before and after, no checks failed.",
                  "Both revisions: 4 passed.",
                  "修改前和修改后，4 项测试通过。",
                  "修改前后均有 4 项测试通过。",
                  f"unittest test_panels.Plain: 4 passed before and after ({first}, {last})."]:
        assert not fx.coding.problem(summary + valid), valid
    for invalid in ["3 tests passed before and after.", "7 tests passed before and after.",
                    "Before and after the edit, 4/7 tests passed.", "Before and after: 3 passed.",
                    "4 tests passed before but failed after.", "4 tests passed before and after, 1 skipped.",
                    "unittest discover: 4 passed before and after.",
                    "unittest test_frame.Framed: 4 passed before and after.",
                    f"4 passed before and after ({first}, {suite}).",
                    f"4 passed before and after ({extra}).", "3 checks passed before and after."]:
        assert fx.coding.problem(summary + invalid), invalid
    old = fx.outcome.receipts[first]
    old["test"]["outcomes"] = {"skipped": 1}
    assert fx.coding.problem(summary + shared)
    old["test"].pop("outcomes")
    old["test_command"]["identity"] = "different"
    assert fx.coding.problem(summary + shared)


def test_none_skipped_requires_the_recorded_zero(settings):
    fx = Fixture(settings, "Run the tests.")
    (fx.root / "panels.py").write_bytes(ORIGINAL.encode())
    source = fx.root / "test_panels.py"
    source.write_bytes((PLAIN + "    @unittest.skip('unavailable')\n    def test_extra(self): pass\n").encode())
    command = "run_command", {"argv": [*RUNNER, "test_panels.py"]}
    measure(fx, command)
    assert not fx.coding.problem("4 passed, 1 skipped.")
    assert fx.coding.problem("4 passed, none skipped.")
    assert fx.coding.problem("4 passed. None were skipped.")
    source.write_bytes(PLAIN.encode())
    measure(fx, command)
    assert not fx.coding.problem("4 passed, none skipped.")
    for unsupported in ["4 passed on the original and current test runs.",
                        "4 passed on the current and original test runs.",
                        "Both revisions: 4 passed.", "修改前和修改后，4 项测试通过。", "修改前后均有 4 项测试通过。"]:
        assert fx.coding.problem(unsupported), unsupported
