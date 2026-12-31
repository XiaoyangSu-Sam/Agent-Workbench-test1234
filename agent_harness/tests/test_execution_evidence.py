"""Ordinary chat exercises real project tests and retains the independent review."""
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.coding_evidence import annotate, safe_test_command, superseded_tests
from agent_harness.runtime.runner_selection import command_scope
from agent_harness.tests.test_coding_preparation import BASE, CANDIDATE, DRIVER, ORIGINAL, PLAN, Fixture, create
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_task_recovery import run_chat


OWNER, FILE = "ratio.py", "test_rate.py"
BEFORE = "def rate(number):\n    return number * 2\n"
AFTER = BEFORE.replace("* 2", "* 3")
TESTS = ("import unittest\nfrom ratio import rate\n"
         "class Rate(unittest.TestCase):\n"
         "    def test_triple(self): self.assertEqual(rate(3), 9)\n"
         "    def test_zero(self): self.assertEqual(rate(0), 0)\n"
         "def test_unused(): assert rate(5) == 12\n")
OTHER = "from unittest import TestCase\nclass Other(TestCase):\n    def test_math(self): self.assertEqual(4, 2+2)\n"
SELECTED = [FILE + "::Rate::test_triple", FILE + "::Rate::test_zero"]
RUNNER = [sys.executable, "-B", "-m", "unittest"]
REQUEST = "Fix ratio.py to triple the value. Run the tests."
READ = "read_file", {"path": OWNER}


@pytest.mark.parametrize("directory,initial,repeat", [
    ("", ["discover"], ["discover", "-q"]),
    ("", [], ["discover", "-v"]),
    ("spec", ["discover", "-s", "spec", "-v"], ["discover", "-s", "spec"]),
])
def test_discovery_repair_and_exact_rerun(settings, skills, directory, initial, repeat):
    root = settings.workspace
    folder = root / directory
    folder.mkdir(exist_ok=True)
    (root / OWNER).write_bytes(BEFORE.encode())
    (folder / FILE).write_bytes(TESTS.encode())
    (folder / "test_math.py").write_bytes(OTHER.encode())
    path = (folder / FILE).relative_to(root).as_posix()
    packets = []
    record, reply, _ = run_chat(settings, skills, REQUEST, [
        READ, ("read_file", {"path": path}), ("run_command", {"argv": RUNNER + initial}),
        write(AFTER, BEFORE, OWNER), ("run_command", {"argv": RUNNER + repeat}),
        "The tests passed.", verdict(packets)])
    assert record["status"] == "completed", (record["error"], reply)
    packet, = packets
    test, = packet["tests"]
    assert test["passed"] == 3 and test["revision"].startswith(packet["revision"])
    assert {p.split("::")[0] for p in test["paths"]} == {path, (folder / "test_math.py").relative_to(root).as_posix()}
    assert packet["observations"][0]["matched_source"] == "verdict"
    assert (root / OWNER).read_bytes() == AFTER.encode()


def test_isolated_short_plan_keeps_the_real_trial_and_review(settings, skills):
    (settings.workspace / OWNER).write_bytes(BEFORE.encode())
    (settings.workspace / FILE).write_bytes(TESTS.encode())
    case = {"behavior": "Triple the input", "argv": RUNNER + ["discover"], "expected": "OK"}
    packets = []
    record, reply, _ = run_chat(settings, skills, REQUEST, [
        READ, ("plan_feature", {"owner": OWNER, "targets": [OWNER], "scenario": case}),
        write(AFTER, BEFORE, OWNER), run(case), "The tests passed.", verdict(packets)])
    assert record["status"] == "completed", (record["error"], reply)
    assert packets[0]["scope"]["impact"] == "isolated"
    assert packets[0]["tests"][0]["passed"] == 2


def annotate_run(fx, argv, result, *, stamp="current"):
    fx.changes.last_revision = stamp
    fx.changes.last_test = ({"runner": "unittest", "passed": 2, "revision": stamp}
                            if result.get("ok") and stamp and not result.get("output_incomplete") else None)
    row = {"status": "observed" if result.get("ok") else "failed"}
    annotate(row, fx.changes, "run_command", {"argv": argv}, result)
    return row


@pytest.mark.parametrize("mode", ["normal", "package", "pattern", "filters", "stale", "unknown_count",
                                  "skipped", "wrong_identity", "hidden", "custom", "truncated", "optimized"])
def test_discovery_credit_requires_a_complete_selection(settings, mode):
    fx = Fixture(settings)
    folder = fx.root
    argv = RUNNER + ["discover"]
    summary = "Ran 2 tests in 0.001s\n\nOK\n"
    content = TESTS
    if mode == "package":
        folder = fx.root / "checks"
        folder.mkdir()
        (folder / "__init__.py").write_bytes(b"")
    if mode == "pattern":
        argv.extend(["-p", "test_r*.py"])
        (folder / "test_math.py").write_bytes(OTHER.encode())
    if mode == "filters":
        argv.extend(["-k", "test"])
    if mode == "optimized":
        argv.insert(1, "-O")
    if mode == "unknown_count":
        content += "    # no more tests\n"
        summary = summary.replace("2 tests", "7 tests")
    if mode == "skipped":
        summary = summary.replace("OK", "OK (skipped=1)")
    if mode == "wrong_identity":
        summary = "test_false (test_other.Fail.test_false) ... ok\n" + summary
    if mode == "hidden":
        fx.files.access = lambda path, write: path.name != FILE
    if mode == "custom":
        content += "def load_tests(loader, tests, pattern): return tests\n"
    (folder / FILE).write_bytes(content.encode())
    result = {"ok": True, "exit_code": 0, "stderr": summary, "output_incomplete": mode == "truncated"}
    row = annotate_run(fx, argv, result, stamp=None if mode == "stale" else "current")
    command = row["test_command"]
    assert command["discovery"] is True
    if mode in {"normal", "package", "pattern"}:
        prefix = "checks/" if mode == "package" else ""
        assert command["selection"] == row["test"]["paths"] == [prefix + path for path in SELECTED]
        assert command["scope"] == ("focused" if mode == "pattern" else "full")
    else:
        assert not command["selection"] and not row.get("test", {}).get("paths")
    assert not safe_test_command(fx.files, {"argv": argv})


def test_failed_discovery_retires_an_overlapping_result(settings):
    fx = Fixture(settings)
    (fx.root / FILE).write_bytes(TESTS.encode())
    fail = ("FAIL: test_triple (test_rate.Rate.test_triple)\n"
            f'  File "{fx.root / FILE}", line 4, in test_triple\nAssertionError: bad rate\n'
            "Ran 2 tests in 0.010s\n\nFAILED (failures=1)\n")
    row = annotate_run(fx, RUNNER + ["discover"], {"ok": False, "exit_code": 1, "stderr": fail})
    assert row["failed_tests"] == SELECTED[:1]
    rows = {"previous": {"test": {"revision": "current", "paths": [FILE]}}, "latest": row}
    assert superseded_tests(rows) == {"previous"}


def test_preparation_explains_expiration_and_keeps_the_pinned_check(settings):
    fx = Fixture(settings)
    fx.feature.start(**PLAN)
    fx.invoke(create("probe.py", DRIVER))
    fx.baseline()
    fx.invoke(write(DRIVER + "\n", DRIVER, "probe.py"))
    detail = list(fx.outcome.receipts.values())[-1]["detail"]
    assert "revision" in detail and BASE["behavior"] in detail and "probe.py" in detail
    assert fx.feature.plan["pins"] and not fx.feature.plan["baseline"]
    with pytest.raises(HarnessError, match="probe.py"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    fx.baseline()
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))


def test_short_plan_cannot_drop_protected_checks(settings):
    fx = Fixture(settings)
    with pytest.raises(HarnessError, match="preserve"):
        fx.feature.start(owner="drawing.py", targets=["drawing.py"], scenario=BASE)


def test_inline_plan_identifies_the_unusable_step_before_editing(settings):
    fx = Fixture(settings)
    invalid = {**BASE, "argv": [sys.executable, "-c", "print(23)"]}
    with pytest.raises(HarnessError, match=r"protected\[0\]\.argv.*Reuse an existing pytest or unittest"):
        fx.feature.start(**{**PLAN, "protected": [invalid]})
    assert not fx.feature.plan and not fx.feature.setup
    assert fx.feature.start(**PLAN)["before_edit"] == [BASE]


@pytest.mark.parametrize("argv,scope", [
    (["pytest", "-q"], "full"),
    (["pytest", "-m", "integration"], "unknown"),
    (["python", "-m", "pytest", "-p", "no:cacheprovider", "-q"], "full"),
    (["python", "-m", "pytest", "-k", "test"], "unknown"),
])
def test_runner_filters_do_not_describe_a_full_suite(argv, scope):
    assert command_scope({"argv": argv}, "pytest", []) == scope


@pytest.mark.parametrize("request_text,read_only", [
    ("Read only. Inspect drawing.py and do not modify it.", True),
    ("Explain how to modify drawing.py.", True),
    ("Update drawing.py. Do not modify palette.py.", False),
])
def test_edit_scope_is_independent_of_a_protected_reference(settings, request_text, read_only):
    fx = Fixture(settings, request_text)
    assert fx.feature.read_only is read_only


@pytest.mark.parametrize("impact,keep,reason", [
    ("isolated", True, True), ("isolated", True, False), ("isolated", False, False),
    (None, False, True), ("shared", False, False), ("shared", True, False),
])
def test_protection_conflicts_identify_all_repairs_at_once(settings, impact, keep, reason):
    fx = Fixture(settings)
    args = {**PLAN, "impact": impact, "protected": PLAN["protected"] if keep else [],
            "reason": PLAN["reason"] if reason else None}
    with pytest.raises(HarnessError) as rejected:
        fx.feature.start(**args)
    feedback = str(rejected.value)
    assert "shared" in feedback and "protected" in feedback
    assert ("Keep all protected" if keep else "original call") in feedback
    assert ("Add reason" in feedback) == (not reason)
    assert not fx.feature.plan and not fx.feature.setup
    corrected = fx.feature.start(**{**PLAN, "impact": None})
    assert corrected["before_edit"] == PLAN["protected"]
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))


def test_existing_test_rejection_leaves_a_new_project_test_route(settings):
    fx = Fixture(settings)
    original = "from drawing import render\ndef test_one(): assert render([1]) == '1'\n"
    extra = "from drawing import render\ndef test_two(): assert render([1, 2]) == '1,2'\n"
    path = fx.root / "test_examples.py"
    path.write_bytes(original.encode())
    fx.feature.start(**PLAN)
    fx.invoke(create("probe.py", DRIVER))
    fx.baseline()
    with pytest.raises(HarnessError, match="new test file.*project"):
        fx.invoke(write(original + extra, original, path.name))
    assert fx.feature.plan["baseline"]
    fx.invoke(create("test_pairs.py", extra))
    assert path.read_bytes() == original.encode() and (fx.root / "test_pairs.py").read_bytes() == extra.encode()
    assert not fx.feature.plan["baseline"] and fx.feature.plan["pins"]
    fx.baseline()
    fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    assert path.read_bytes() == original.encode()


def test_declaring_isolation_cannot_remove_an_existing_baseline(settings):
    fx = Fixture(settings, "Update drawing.py.")
    fx.feature.start(**PLAN)
    fx.invoke(create("probe.py", DRIVER))
    fx.baseline()
    original = dict(fx.feature.plan["baseline"])
    with pytest.raises(HarnessError, match="Restore all protected.*shared"):
        fx.feature.start(**{**PLAN, "impact": "isolated", "protected": []})
    assert original and fx.feature.plan["baseline"] == original and fx.feature.plan["impact"] == "shared"
