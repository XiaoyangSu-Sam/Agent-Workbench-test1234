"""Selected exception assertions must exercise a real product call."""
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.python_checks import driver_matches, python_coverage
from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_feature_delivery import write
from agent_harness.tests.test_feature_routes import case, measure


OWNER = "seats.py"
OLD = "def reserve(n):\n    if n < 1: raise ValueError('too few')\n    return n\n"
NEW = OLD.replace("return n", "return min(n, 5)")
CHECKS = """from unittest import TestCase
from seats import reserve as book

class Seats(TestCase):
    def test_limit(self):
        self.assertEqual(book(9), 5)
    def test_minimum(self):
        with self.assertRaises(ValueError):
            book(-1)
"""
BASE = case("Reject an empty reservation", "test_seats.Seats.test_minimum")
LIMIT = case("Limit reservation size", "test_seats.Seats.test_limit")


def fixture(settings, source=CHECKS, baseline=BASE):
    fx = Fixture(settings, "Limit each reservation to five in seats.py. Preserve the minimum size.")
    (fx.root / OWNER).write_bytes(OLD.encode())
    (fx.root / "test_seats.py").write_bytes(source.encode())
    fx.invoke(("read_file", {"path": OWNER}))
    fx.feature.start(owner=OWNER, targets=[OWNER], impact="shared", reason="Same entry point.",
                     protected=[baseline], scenario=LIMIT)
    return fx


def test_real_method_verdict_allows_edit_but_still_requires_candidate_rerun(settings):
    fx = fixture(settings)
    before, result = measure(fx, BASE)
    check = result["feature_check"]
    assert result["ok"] and check["execution_verified"] and check["passed"], check
    assert check["matched_source"] == "verdict" and not check["values"]
    fx.invoke(write(NEW, OLD, OWNER))
    assert measure(fx, LIMIT)[1]["feature_check"]["passed"]
    assert fx.feature.inspect()[2]
    after, result = measure(fx, BASE)
    assert result["feature_check"]["passed"] and after != before
    assert not fx.feature.inspect()[2]
    assert not python_coverage(fx.root, "", [OWNER], ["test_seats.py::Seats::test_minimum"])


@pytest.mark.parametrize("body", ["raise ValueError()", "other()", "book(1)\n            raise ValueError()",
                                  "book(other())", "other(book(1))"])
def test_green_unrelated_exception_method_cannot_unlock_an_edit(settings, body):
    source = CHECKS.replace("book(-1)", body) + "\ndef other(*args): raise ValueError()\n"
    fx = fixture(settings, source)
    _, result = measure(fx, BASE)
    assert result["ok"] and not result["feature_check"]["execution_verified"]
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(NEW, OLD, OWNER))


def test_pytest_raises_alias_and_match_are_checked_by_real_runner(settings):
    source = """import pytest as pt
import seats as model
def test_short():
    with pt.raises(ValueError, match='too few'):
        model.reserve(0)
"""
    argv = [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", "test_seats.py::test_short"]
    baseline = dict(BASE, argv=argv, expected="1 passed")
    fx = fixture(settings, CHECKS + source, baseline)
    _, result = measure(fx, baseline)
    assert result["ok"] and result["feature_check"]["execution_verified"] and result["feature_check"]["passed"]
    assert not driver_matches(source.replace("pt.raises", "unrelated.raises"), [OWNER], tests=True, runner="pytest")
    assert not driver_matches(source.replace("model.reserve(0)", "raise ValueError('too few')"),
                              [OWNER], tests=True, runner="pytest")


def test_selected_exception_method_needs_a_bound_assertion_and_direct_import(settings):
    fx = fixture(settings)
    def covers(code):
        return driver_matches(code, [OWNER], tests=True, selectors=["Seats", "test_minimum"],
                              runner="unittest", files=fx.files)

    assert covers(CHECKS.replace("assertRaises(ValueError)", "assertRaisesRegex(ValueError, 'too few')"))
    assert not covers(CHECKS.replace("book(-1)", "pass"))
    assert not covers(CHECKS.replace("class Seats", "def book(n): raise ValueError()\nclass Seats"))
    assert not covers(CHECKS.replace("    def test_limit", "    def assertRaises(self, error): pass\n    def test_limit"))
    assert not covers("import unittest\n" + CHECKS.replace("    def test_minimum",
                                                          "    @unittest.skip('later')\n    def test_minimum"))


@pytest.mark.parametrize("call", ["seats.absent(1)", "seats.assert_missing(1)", "seats.reserve(1, typo=True)", "seats.reserve()",
                                  "seats.reserve(1, n=2)", "seats.reserve(1, 2)"])
def test_argument_or_attribute_error_does_not_exercise_the_product(settings, call):
    source = "import seats\n" + CHECKS.replace("assertRaises(ValueError)", "assertRaises(Exception)").replace(
        "book(-1)", call)
    fx = fixture(settings, source)
    _, result = measure(fx, BASE)
    assert result["ok"] and not result["feature_check"]["execution_verified"]
    assert python_coverage(fx.root, "", [OWNER], ["test_seats.py::Seats::test_minimum"])


def test_exception_call_checks_the_current_definition_and_parameter_kinds(settings):
    fx = fixture(settings)
    target = fx.root / OWNER
    target.write_text("def reserve(size, /, region='local', *, quota): raise ValueError()\n")

    def matches(args):
        return driver_matches(CHECKS.replace("book(-1)", f"book({args})"), [OWNER], tests=True,
                              selectors=["Seats", "test_minimum"], runner="unittest", files=fx.files)

    assert matches("-2, quota=2")
    assert not matches("size=-2, quota=2") and not matches("-2")
    target.write_text(OLD + "\nreserve = None\n")
    assert not matches("-1")
    target.write_text(OLD)
    assert matches("-1")
    fx.files.access = lambda path, write: False
    assert not matches("-1")
