"""Bound verification to real risks, current revisions and distinct observed results."""
import asyncio
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.feature_delivery import signature
from agent_harness.tests.test_coding_preparation import BASE, CANDIDATE, DRIVER, FLIP, ORIGINAL, PLAN, Fixture
from agent_harness.tests.test_feature_delivery import write
from agent_harness.tests.test_protected_method import stage
from agent_harness.tests.test_runner_values import run


ISOLATED = {**PLAN, "impact": "isolated", "protected": []}


@pytest.mark.parametrize("wording", ["Add optional metadata to the default screen by default.",
                                     "Add an opt-in label.", "添加可选标注，默认显示。"])
def test_wording_alone_does_not_create_a_regression_but_a_changed_interface_does(settings, wording):
    fx = Fixture(settings, wording)
    assert fx.feature.start(**ISOLATED)["before_edit"] == []
    with pytest.raises(HarnessError, match="public interface"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))


@pytest.mark.parametrize("request_text", ["Preserve the old format.", "Keep the default output.", "保留默认行为。"])
def test_explicit_protection_still_requires_the_original(settings, request_text):
    fx = Fixture(settings, request_text)
    with pytest.raises(HarnessError, match="preserve"):
        fx.feature.start(**ISOLATED)


OTHER = {**BASE, "behavior": "Single item", "expected": "4"}


@pytest.mark.parametrize("late", [True, False])
def test_one_probe_can_cover_distinct_original_conditions_without_pre_running_the_new_option(settings, late):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER + "print(render([4]))\n")
    if late:
        original = stage(fx, BASE, run(fx.root, BASE["argv"]))
    status = fx.feature.start(**{**PLAN, "protected": [BASE, OTHER]})
    assert status["before_edit"] == ([] if late else [BASE, OTHER])
    if not late:
        original = stage(fx, BASE, run(fx.root, BASE["argv"]))
    assert {r["receipt"] for r in fx.feature.plan["baseline"].values()} == {original}
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    stage(fx, FLIP, run(fx.root, FLIP["argv"]))
    current = stage(fx, BASE, run(fx.root, BASE["argv"]))
    _, observations, problem = fx.feature.inspect()
    assert not problem and [r["receipt"] for r in observations[1:]] == [current, current]
    # Both literal values remain present but the original output changed.
    stage(fx, BASE, {"ok": True, "exit_code": 0, "stdout": "7,8\n4\nextra\n"})
    assert "Failed example" in fx.feature.inspect()[2]


@pytest.mark.parametrize("extra", ["", "print('4')\n"])
def test_missing_value_or_echo_cannot_confirm_another_condition(settings, extra):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER + extra)
    fx.feature.start(**{**PLAN, "protected": [BASE, OTHER]})
    result = run(fx.root, BASE["argv"])
    receipt = stage(fx, BASE, result)
    assert not result["feature_check"]["passed"]
    assert not fx.outcome.receipts[receipt]["check"]["passed"]
    assert signature(OTHER) not in fx.feature.plan["baseline"]
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))


@pytest.mark.parametrize("probe,valid", [
    ("print(render([7,8]) + '\\n4')", False),
    ("item = '4'\nprint(render([7,8]), item, sep='\\n')", False),
    ("print(render([7,8]), render([4]), sep='\\n')", True),
    ("for items in ([7,8], [4]):\n    print(render(items))", True),
])
def test_shared_values_need_independent_sources_not_distinct_print_statements(settings, probe, valid):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text("from drawing import render\n" + probe + "\n")
    fx.feature.start(**{**PLAN, "protected": [BASE, OTHER]})
    result = run(fx.root, BASE["argv"])
    assert result["stdout"] == "7,8\n4\n"
    stage(fx, BASE, result)
    assert result["feature_check"]["passed"] is valid


def test_one_runner_verdict_is_not_two_product_results(settings):
    fx = Fixture(settings)
    (fx.root / "test_shapes.py").write_text(
        "import unittest\nfrom drawing import render\nclass Shape(unittest.TestCase):\n"
        "    def test_shape(self): self.assertEqual(render([7, 8]), '7,8')\n")
    argv = [sys.executable, "-B", "-m", "unittest", "test_shapes"]
    cases = [{**BASE, "argv": argv, "expected": "OK"}, {**OTHER, "argv": argv, "expected": "Ran 1 test"}]
    fx.feature.start(**{**PLAN, "protected": cases})
    result = run(fx.root, argv)
    assert result["ok"]
    stage(fx, cases[0], result)
    assert not result["feature_check"]["passed"] and not fx.feature.plan["baseline"]


def test_a_single_test_can_check_two_distinct_asserted_returns(settings):
    fx = Fixture(settings)
    (fx.root / "test_shapes.py").write_text(
        "import unittest\nfrom drawing import render\nclass Shape(unittest.TestCase):\n"
        "    def test_shape(self):\n"
        "        first = render([7, 8])\n        self.assertEqual(first, '7,8')\n        print(first)\n"
        "        last = render([4])\n        self.assertEqual(last, '4')\n        print(last)\n")
    argv = [sys.executable, "-B", "-m", "unittest", "test_shapes"]
    cases = [{**c, "argv": argv, "source": "value"} for c in (BASE, OTHER)]
    fx.feature.start(**{**PLAN, "protected": cases})
    result = run(fx.root, argv)
    stage(fx, cases[0], result)
    assert result["feature_check"]["passed"] and len(fx.feature.plan["baseline"]) == 2


def test_new_behavior_and_integration_can_share_one_run_with_original_unchanged(settings):
    fx = Fixture(settings, "Add a scaling feature and preserve the original renderer.")
    (fx.root / "probe.py").write_text("from drawing import render\nprint(render([7, 8]))\n")
    (fx.root / "test_scale.py").write_text(
        "import unittest\nfrom drawing import render, scale\nclass Scale(unittest.TestCase):\n"
        "    def test_scaled_rendering(self):\n"
        "        self.assertEqual(scale([7, 8]), [14, 16])\n"
        "        self.assertEqual(render(scale([7, 8])), '14,16')\n")
    case = {"behavior": "Scale values and render them", "expected": "OK",
            "argv": [sys.executable, "-B", "-m", "unittest", "test_scale"]}
    fx.feature.start(**{**PLAN, "scenario": case})
    stage(fx, BASE, run(fx.root, BASE["argv"]))
    source = ORIGINAL + "\ndef scale(items):\n    return [n * 2 for n in items]\n"
    fx.invoke(write(source, ORIGINAL, "drawing.py"))
    stage(fx, case, run(fx.root, case["argv"]))
    stage(fx, BASE, run(fx.root, BASE["argv"]))
    _, observations, gap = fx.feature.inspect()
    assert not gap and observations[0]["verdict"] == ["Ran 1 test", "OK"]
    assert observations[1]["actual"] == observations[1]["baseline"]["actual"] == "7,8"
    assert (fx.root / "drawing.py").read_bytes().startswith(ORIGINAL.encode())


def test_later_supplementary_failure_retires_success_and_invalidates_review(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER)
    fx.feature.start(**PLAN)
    stage(fx, BASE, run(fx.root, BASE["argv"]))
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    for case in [FLIP, BASE]:
        stage(fx, case, run(fx.root, case["argv"]))
    extra = {"argv": [*BASE["argv"], "more"]}
    packets = []

    async def review(packet):
        packets.append(packet)
        return {"approved": not packet["failed_runs"], "finding": "Inspect the failed command."}

    async def emit(*args):
        pass

    fx.feature.review, fx.feature.emit = review, emit
    fx.feature.read_diff = lambda: [{"path": "drawing.py", "diff": "updated renderer"}]
    # Both the no-extra and passing-extra reviews have already been cached.
    assert not asyncio.run(fx.feature.problem())
    good = stage(fx, extra, run(fx.root, extra["argv"]))
    assert not asyncio.run(fx.feature.problem())
    assert packets[-1]["additional_runs"][0]["receipt"] == good
    failed = stage(fx, extra, {"ok": False, "exit_code": 1, "stdout": "7,8"})
    assert "Inspect the failed command" in asyncio.run(fx.feature.problem())
    assert len(packets) == 3 and not packets[-1]["additional_runs"]
    assert packets[-1]["failed_runs"][0]["receipt"] == failed
    assert fx.outcome.receipts[good]["historical"]
    fx.outcome.report("working", goal="Check rendering", criteria=["Inspect the additional input."])
    with pytest.raises(HarnessError):
        fx.outcome.report("completed", evidence=[
            {"criterion": 1, "receipt": good, "observation": "The additional input succeeded."}])


def test_rerun_invalidates_only_the_failed_case_in_the_current_index(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER)
    fx.feature.start(**PLAN)
    stage(fx, BASE, run(fx.root, BASE["argv"]))
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    kept = stage(fx, BASE, run(fx.root, BASE["argv"]))
    first = stage(fx, FLIP, run(fx.root, FLIP["argv"]))
    stage(fx, FLIP, {"ok": True, "exit_code": 0, "stdout": "unexpected"})
    checks = fx.coding.evidence_index()["checks"]
    assert first not in checks and kept in checks
    assert "Failed example" in fx.feature.inspect()[2]
    latest = stage(fx, FLIP, run(fx.root, FLIP["argv"]))
    assert latest in fx.coding.evidence_index()["checks"]
    assert not fx.feature.inspect()[2]
