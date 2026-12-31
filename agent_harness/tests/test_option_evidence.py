"""Option coverage follows observed API changes independent of the user's phrasing."""
import sys

import pytest

from agent_harness.runtime.coding_evidence import coverage_problem
from agent_harness.runtime.python_checks import option_signatures, python_coverage
from agent_harness.tests.test_coding_preparation import (BASE, CANDIDATE, DRIVER, FLIP, ORIGINAL,
                                                         PLAN, PLAN_TOOL, READ, Fixture, create)
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_goal_delivery import attach, call
from agent_harness.tests.test_task_recovery import run_chat
from agent_harness.errors import HarnessError


ORIGIN = "def render(items, verbose=False):\n    return items\n"
REPAIRED = ("def render(items, verbose=False, *, flip=False):\n"
            "    if verbose: print('running')\n"
            "    return items[::-1] if flip else items\n")
BROKEN = REPAIRED.replace("else items", "else []")
ON = ("import unittest\nfrom drawing import render\nclass Order(unittest.TestCase):\n"
      "    def test_mode(self): self.assertEqual(render([1,2], flip=True), [2,1])\n")
OFF = "    def test_original(self): self.assertEqual(render([1,2]), [1,2])\n"


@pytest.mark.parametrize("prompt", ["Reverse the values when requested.", "按要求反转顺序。", "Add an optional mode."])
@pytest.mark.parametrize("metadata", [False, True])
def test_signature_bound_and_legacy_mode_checks(settings, prompt, metadata):
    root = settings.workspace
    product = root / "drawing.py"
    product.write_text(ORIGIN)
    baseline = option_signatures(root, [product.name]) if metadata else None
    tests = root / "test_drawing.py"

    def evidence():
        return python_coverage(root, prompt, [product.name], [tests.name], baseline_options=baseline)

    product.write_text(BROKEN)
    tests.write_text(ON)
    assert "default" in evidence()
    product.write_text(REPAIRED)
    tests.write_text(ON + OFF)
    assert not evidence()
    assert not coverage_problem(root, prompt, [product.name], [tests.name], baseline_options=baseline)
    tests.write_text(ON.split("    def test_mode")[0] + OFF)
    assert "opt-in" in evidence()


def test_unrelated_historical_parameter_is_excluded_by_actual_signature(settings):
    root = settings.workspace
    product = root / "drawing.py"
    product.write_text(ORIGIN + "\ndef simple(data): return data\n")
    baseline = option_signatures(root, [product.name])
    assert baseline == {"drawing.py": {"render": ["verbose"], "simple": []}}
    assert option_signatures(root, [product.name], access=lambda *_: False) == {}
    product.write_text(REPAIRED.replace("if verbose: print('running')", "if verbose: return items + items"))
    tests = root / "test_drawing.py"
    tests.write_text(ON + OFF)
    assert not python_coverage(root, "Change the order.", [product.name], [tests.name], baseline_options=baseline)


def test_old_signature_requires_new_mode_even_when_another_function_is_asserted(settings):
    root = settings.workspace
    product = root / "drawing.py"
    product.write_text(ORIGIN)
    baseline = option_signatures(root, [product.name])
    product.write_text(BROKEN + "\ndef other(): return 1\n")
    test = root / "test_drawing.py"
    test.write_text("from drawing import other\ndef test_works(): assert other() == 1\n")
    assert "render(flip)" in coverage_problem(root, "Change ordering.", [product.name], [test.name],
                                              baseline_options=baseline)


def test_isolated_plan_cannot_add_public_flag_without_protected_case(settings):
    fx = Fixture(settings, "Change the order in drawing.py when asked.")
    fx.feature.start(**{**PLAN, "impact": "isolated", "protected": []})
    with pytest.raises(HarnessError, match="original call"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    assert (fx.root / "drawing.py").read_bytes() == ORIGINAL.encode()


def test_local_goal_reopen_keeps_signature_and_blocks_partial_success(settings, skills):
    product = settings.workspace / "drawing.py"
    tests = settings.workspace / "test_drawing.py"
    product.write_bytes(ORIGIN.encode())
    prompt = ["Change drawing.py to allow reverse order on request."]
    original, _ = attach(settings, skills, scope="local")
    original.bind_request(prompt, starting=True)
    product.write_bytes(BROKEN.encode())
    tests.write_bytes(ON.encode())
    reopened, tools = attach(settings, skills, scope="local")
    reopened.bind_request(prompt, starting=False)
    assert reopened.baseline_options == {"drawing.py": {"render": ["verbose"]}}
    narrow = call(tools, "verify_goal_project")
    assert narrow["exit_code"] == 0 and not narrow["ok"]
    assert "default" in narrow["receipt"]["detail"] and not reopened.completion()[0]
    tests.write_bytes((ON + OFF).encode())
    broken = call(tools, "verify_goal_project")
    assert broken["exit_code"] != 0 and not broken["ok"]
    product.write_bytes(REPAIRED.encode())
    final = call(tools, "verify_goal_project")
    assert final["ok"] and final["receipt"]["passed_tests"] == 2 and reopened.completion()[0]


@pytest.mark.parametrize("request_text", ["Revise drawing.py to support reversed values.", "请修改 drawing.py 支持反序。"])
def test_ordinary_feature_evidence_protects_original_without_keyword(settings, skills, request_text):
    product = settings.workspace / "drawing.py"
    product.write_bytes(ORIGINAL.encode())
    prepared = create("probe.py", DRIVER)
    packets = []
    result, reply, _ = run_chat(settings, skills, request_text, [
        READ, PLAN_TOOL, prepared, run(BASE), write(CANDIDATE, ORIGINAL, "drawing.py"),
        run(FLIP), run(BASE), "Ready.", verdict(packets)])
    assert result["status"] == "completed", reply
    assert packets[0]["observations"][1]["actual"] == "7,8"


def test_ordinary_change_cannot_use_green_opt_in_only_test(settings, skills):
    product = settings.workspace / "drawing.py"
    product.write_bytes(ORIGINAL.encode())
    check = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", "test_drawing.py"]})
    body = ("import unittest\nfrom drawing import render\nclass Choice(unittest.TestCase):\n"
            "    def test_switch(self): self.assertEqual(render([7,8], reverse=True), '8,7')\n")
    result, reply, _ = run_chat(settings, skills, "Revise drawing.py and run the tests.", [
        READ, PLAN_TOOL, create("probe.py", DRIVER), create("test_drawing.py", body), run(BASE),
        write(CANDIDATE, ORIGINAL, "drawing.py"), run(FLIP), run(BASE), check, "All tests passed."])
    assert result["status"] == "blocked" and "default" in reply, reply
