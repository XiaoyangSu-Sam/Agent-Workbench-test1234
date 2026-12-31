"""A separate test can extend a verified change without replacing its original checks."""
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.change_receipts import revision, snapshot
from agent_harness.runtime.coding_evidence import annotate
from agent_harness.runtime.python_checks import parse, python_coverage
from agent_harness.runtime.runner_values import asserted_comparisons
from agent_harness.team_revision import passed_tests
from agent_harness.tests.test_coding_preparation import (
    BASE, BOTH, CANDIDATE, CHECK, DRIVER, FLIP, ORIGINAL, PLAN, PLAN_TOOL, PROMPT, READ, TEST, Fixture, create,
)
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_protected_method import stage
from agent_harness.tests.test_runner_values import run as execute
from agent_harness.tests.test_task_recovery import run_chat


def amended(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_bytes(DRIVER.encode())
    (fx.root / "test_original.py").write_bytes(TEST.encode())
    (fx.root / "inputs.csv").write_bytes(b"unchanged")
    fx.feature.start(**PLAN)
    stage(fx, BASE, execute(fx.root, BASE["argv"]))
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    return fx


def check(fx, command, **flags):
    result = {**execute(fx.root, command["argv"]), **flags}
    receipt = fx.outcome.observe("run_command", command, {"ok": True, "result": result})
    row = fx.outcome.receipts[receipt]
    stamp = revision(snapshot(fx.files)[0])
    fx.changes.last_revision = stamp
    fx.changes.last_test = None
    if result["ok"] and "-m" in command["argv"] and (count := passed_tests("unittest", result)):
        fx.changes.last_test = {"revision": stamp, "runner": "unittest", "passed": count}
    annotate(row, fx.changes, "run_command", command, result)
    fx.feature.observe(command, result, receipt)
    return row, result


def test_plan_identifies_available_checks_before_preparation(settings):
    fx = Fixture(settings)
    hint = fx.feature.start(**PLAN)["instruction"]
    assert "same input" in hint and "project test" in hint and "separate" in hint


def test_real_independent_tests_after_source_use_the_original_proof(settings, skills):
    root = settings.workspace
    (root / "drawing.py").write_bytes(ORIGINAL.encode())
    (root / "test_original.py").write_bytes(TEST.encode())
    (root / "probe.py").write_bytes(DRIVER.encode())
    packets = []
    result, answer, _ = run_chat(settings, skills, PROMPT + " Save and run regression tests for both cases.", [
        READ, PLAN_TOOL, run(BASE), write(CANDIDATE, ORIGINAL, "drawing.py"),
        create("test_drawing.py", BOTH), CHECK, run(FLIP), run(BASE), "Both tests passed.", verdict(packets)])
    assert result["status"] == "completed", (result["error"], answer)
    assert (root / "test_original.py").read_bytes() == TEST.encode()
    assert (root / "test_drawing.py").read_bytes() == BOTH.encode()
    packet, = packets
    new, old = packet["observations"]
    assert new["revision"] == old["revision"] == packet["tests"][0]["revision"]
    assert old["baseline"]["revision"] != old["revision"]
    assert old["baseline"]["actual"] == old["actual"] == "7,8"


def test_late_test_requires_current_assertions_and_keeps_the_original_fixed(settings):
    fx = amended(settings)
    baseline = dict(fx.feature.plan["baseline"])
    revision_before = fx.feature.setup["revision"]
    for case in [FLIP, BASE]:
        stage(fx, case, execute(fx.root, case["argv"]))
    assert not fx.feature.inspect()[2]
    fx.invoke(create("test_drawing.py", BOTH))
    assert fx.feature.plan["baseline"] == baseline and fx.feature.setup["revision"] == revision_before
    assert fx.feature.inspect()[2] and not fx.feature.missing_baselines()
    for case in [BASE, FLIP]:
        stage(fx, case, execute(fx.root, case["argv"]))
    assert "test_drawing.py" in fx.feature.inspect()[2]
    row, _ = check(fx, CHECK[1])
    assert not fx.feature.inspect()[2]
    row["historical"] = True
    assert "test_drawing.py" in fx.feature.inspect()[2]
    with pytest.raises(HarnessError):
        fx.invoke(write(TEST, BOTH, "test_drawing.py"))
    (fx.root / "inputs.csv").write_bytes(b"substitution")
    assert "outside the plan" in fx.feature.inspect()[2]
    with pytest.raises(HarnessError, match="outside this plan"):
        fx.invoke(create("test_new.py", BOTH))


@pytest.mark.parametrize("action", [
    write(BOTH, TEST, "test_original.py"), write(DRIVER + "\n", DRIVER, "probe.py"),
    write("substitution", "unchanged", "inputs.csv"),
    create("test_echo.py", "from drawing import render\nprint(render([1]))\n"),
    create("test_side_effect.py", BOTH + "open('inputs.csv', 'w')\n"),
    create("tests/conftest.py", BOTH), create("tests/__init__.py", BOTH),
])
def test_the_late_route_cannot_change_inputs_or_install_runner_hooks(settings, action):
    fx = amended(settings)
    with pytest.raises(HarnessError):
        fx.invoke(action)
    assert (fx.root / "test_original.py").read_bytes() == TEST.encode()
    assert (fx.root / "probe.py").read_bytes() == DRIVER.encode()
    assert (fx.root / "inputs.csv").read_bytes() == b"unchanged"


SPLIT = ("def render(items, reverse=False):\n"
         "    if reverse: return ','.join(map(str, items[::-1]))\n"
         "    return ','.join(map(str, items))\n")
MIXED = BOTH.replace("render([7, 8], reverse=True), '8,7'", "render([9, 3], reverse=True), '3,9'")
INLINE = "from drawing import render as show\nassert show([4, 1]) == '4,1'\nassert show([4, 1], reverse=True) == '1,4'"
OLD_TEST = {**BASE, "argv": [*CHECK[1]["argv"][:-1], "test_drawing.Rendering.test_old"], "expected": "OK"}
NEW_TEST = {**FLIP, "argv": CHECK[1]["argv"], "expected": "OK"}
MIXED_PLAN = {**PLAN, "scenario": NEW_TEST, "protected": [OLD_TEST]}


def split_calls(settings, *, script=False):
    fx = Fixture(settings)
    (fx.root / "test_drawing.py").write_bytes(MIXED.encode())
    if script:
        (fx.root / "compare.py").write_bytes(INLINE.encode())
    fx.feature.start(**MIXED_PLAN)
    check(fx, OLD_TEST)
    fx.invoke(write(SPLIT, ORIGINAL, "drawing.py"))
    for case in (OLD_TEST, NEW_TEST):
        check(fx, case)
    assert "matched input" in fx.feature.inspect()[2]
    return fx


def inline(code=INLINE, *flags):
    return {"argv": [sys.executable, "-B", *flags, "-c", code]}


def test_chat_reuses_a_real_comparison_without_an_extra_test_file(settings, skills):
    root = settings.workspace
    (root / "drawing.py").write_bytes(ORIGINAL.encode())
    (root / "test_drawing.py").write_bytes(MIXED.encode())
    packets = []
    result, answer, _ = run_chat(settings, skills, PROMPT + " Run the existing tests.", [
        READ, ("plan_feature", MIXED_PLAN), run(OLD_TEST), write(SPLIT, ORIGINAL, "drawing.py"),
        run(NEW_TEST), run(OLD_TEST), ("run_command", inline()), "2 tests passed.", verdict(packets)])
    assert result["status"] == "completed", (answer, result["error"])
    assert len(packets) == 1 and [v["path"] for v in packets[0]["diff"]] == ["drawing.py"]
    assert (root / "test_drawing.py").read_bytes() == MIXED.encode()
    assert len([e for e in result["events"] if e["type"] == "tool_started"
                and e["data"]["name"] == "run_command"]) == 4


@pytest.mark.parametrize("script", [False, True])
def test_an_executed_same_input_probe_supplements_saved_examples(settings, script):
    fx = split_calls(settings, script=script)
    command = {"argv": [sys.executable, "-B", "compare.py"]} if script else inline(INLINE, "-X", "utf8")
    row, result = check(fx, command)
    assert result["ok"] and not fx.feature.inspect()[2]
    assert INLINE not in str(fx.outcome.checkpoint())
    assert not fx.coding.problem("2 tests passed.")
    row["historical"] = True
    assert "matched input" in fx.feature.inspect()[2]
    assert fx.coding.problem("2 tests passed.")
    check(fx, command)
    check(fx, command, output_incomplete=True)
    assert "matched input" in fx.feature.inspect()[2]


@pytest.mark.parametrize("command", [
    inline(INLINE.replace("[4, 1], reverse", "[7, 1], reverse").replace("1,4", "1,7")),
    inline(INLINE.replace("assert ", "print(").replace("1'\n", "1')\n") + ")"),
    inline(INLINE.replace("1,4", "1,7")), inline(INLINE, "-O"),
    inline(INLINE.replace("assert show([4, 1],", "if False: assert show([4, 1],")),
    inline(INLINE.replace("assert show([4, 1])", "assert show([4, 1], reverse=False)")),
    inline(INLINE.replace("assert show", "assert True or show")),
])
def test_invalid_or_unmatched_probes_do_not_replace_a_comparison(settings, command):
    fx = split_calls(settings)
    check(fx, command)
    assert "matched input" in fx.feature.inspect()[2]


def test_a_selected_independent_test_can_fill_the_gap_without_another_plan(settings):
    fx = split_calls(settings)
    fx.invoke(create("test_pair.py", BOTH))
    for case in reversed(fx.feature.plan["cases"]):
        check(fx, case)
    runner = CHECK[1]["argv"][:-1]
    check(fx, {"argv": runner + ["test_pair.Rendering.test_old"]})
    assert "matched input" in fx.feature.inspect()[2]
    row, _ = check(fx, {"argv": runner + ["test_pair.py"]})
    assert not fx.feature.inspect()[2]
    assert not fx.coding.problem("2 tests passed.")
    row["historical"] = True
    assert fx.feature.inspect()[2]


def test_fixed_discovery_needs_a_file_outside_its_selection(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_bytes(DRIVER.encode())
    (fx.root / "test_old.py").write_bytes(TEST.encode())
    before = {**BASE, "argv": [*CHECK[1]["argv"][:-1], "discover"], "expected": "OK"}
    fx.feature.start(**{**PLAN, "protected": [before]})
    check(fx, before)
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    with pytest.raises(HarnessError, match="discovery selection"):
        fx.invoke(create("test_extra.py", BOTH))
    fx.invoke(create("extra_test.py", BOTH))
    check(fx, {"argv": [*CHECK[1]["argv"][:-1], "extra_test.py"]})
    check(fx, FLIP)
    check(fx, before)
    assert not fx.feature.inspect()[2]


@pytest.mark.parametrize("body,accept", [
    ("assert show(8) == 8\nassert show(items=8, reverse=True) == -8", True),
    ("n = 8\na = show(n)\nb = show(n, True)\nprint(a, b)\nassert -8 == b\nassert a == 8", True),
    ("assert show(8) == 8\nassert show(8, reverse=False) == 8", False),
    ("assert show(8) == 8\nassert show(8, reverse=True) == show(8)", False),
    ("assert show(8) == 8\nassert show(items=9, reverse=True) == -9", False),
    ("n = 8\na = show(n)\nn = 9\nb = show(n, True)\nassert -9 == b\nassert a == 8", False),
    ("n = show(8)\nassert show(n) == 8\nassert show(n, True) == -8", False),
    ("n = [8]\nassert show(n) == [8]\nassert show(n, True) == [-8]", False),
    ("assert show(True) == 1\nassert show(1, reverse=True) == -1", False),
])
def test_comparison_binds_literals_to_the_same_parameter_and_function(body, accept):
    code = "from drawing import render as show\n" + body
    source = parse("def render(items, reverse=False): return -items if reverse else items")
    contrasts = asserted_comparisons(code, "drawing.py", source, {"render": []})
    assert contrasts == ([("drawing.py", "render", "reverse")] if accept else [])


@pytest.mark.parametrize("expr,accept", [
    ("self.assertNotEqual(size(4), size(4, []))", True),
    ("assert size(4, marks=[]) != size(4)", True),
    ("assert size(4) != size(5, [])", False),
    ("self.assertNotEqual(size(4), 0)", False),
    ("self.assertNotEqual(size(4), size(4, None))", False),
])
def test_an_executed_difference_can_prove_the_effect_of_an_empty_value(tmp_path, expr, accept):
    (tmp_path / "metrics.py").write_text("def size(n, marks=None): return n if marks is None else len(marks)\n")
    path = "test_metrics.py"
    (tmp_path / path).write_text("import unittest\nfrom metrics import size\nclass Metrics(unittest.TestCase):\n"
                                 "    def test_diff(self): " + expr + "\n")
    test = {"runner": "unittest", "passed": 1, "paths": [path]}
    def gap(runs):
        return python_coverage(tmp_path, "", ["metrics.py"], [path],
                               baseline_options={"metrics.py": {"size": []}}, runs=runs)
    assert (not gap([test])) is accept
    assert gap([]) and gap([{**test, "optimized": True}])
