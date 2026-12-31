"""Only an observed difference can distinguish an empty option from omission."""
import sys

import pytest

from agent_harness.runtime.coding_evidence import runner_scope, test_gap as evidence_gap
from agent_harness.runtime.files import FileTools
from agent_harness.runtime.python_checks import python_coverage
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_goal_delivery import attach, call
from agent_harness.tests.test_task_recovery import run_chat

ORIGINAL = "def weight(n): return n\n"
UPDATED = "def weight(n, factors=None):\n    if factors is None: return n\n    return sum(factors)\n"
HEADER = """import unittest
from parcels import weight

class Scale(unittest.TestCase):
    def test_limits(self):
"""
OLD = "        self.assertEqual(weight(4), 4)\n"
EMPTY = "        self.assertEqual(weight(4, factors=[]), 0)\n"
PRIOR = {"parcels.py": {"weight": []}}


def test_local_goal_empty_requires_actual_different_outcome(settings, skills):
    root = settings.workspace
    product = root / "parcels.py"
    product.write_text(ORIGINAL)
    goal, tools = attach(settings, skills, scope="local")
    goal.bind_request(["Update parcels.py to handle explicit factors."], True)
    checks = root / "test_weight.py"
    product.write_text(UPDATED.replace("factors is None", "not factors"))
    checks.write_text(HEADER + OLD + EMPTY.replace("), 0)", "), 4)"))
    same = call(tools, "verify_goal_project")
    assert same["exit_code"] == 0 and not same["ok"] and "opt-in" in same["receipt"]["detail"]
    checks.write_text(HEADER + OLD + EMPTY)
    failed = call(tools, "verify_goal_project")
    assert failed["exit_code"] != 0 and not goal.completion()[0]
    product.write_text(UPDATED)
    different = call(tools, "verify_goal_project")
    assert different["exit_code"] == 0 and different["receipt"]["passed_tests"] == 1
    assert different["ok"] and goal.completion()[0], different["receipt"]["detail"]


def test_planned_and_reported_contrast(settings, skills):
    (settings.workspace / "parcels.py").write_bytes(ORIGINAL.encode())
    command = [sys.executable, "-B", "-m", "unittest"]
    before = dict(argv=command + ["test_weight.Scale.test_original"], behavior="Original weight", expected="OK")
    after = dict(argv=command + ["test_weight.Scale.test_limits"], behavior="Explicit factors", expected="OK")
    plan = dict(owner="parcels.py", targets=["parcels.py"], impact="shared", scenario=after, protected=[before],
                reason="The function also handles explicit factors.")
    body = HEADER + OLD + EMPTY + "    def test_original(self):\n" + OLD
    packets = []
    (settings.workspace / "test_weight.py").write_text(body)
    result, answer, _ = run_chat(settings, skills, "Add optional factors to parcels.py. Run the tests.", [
        ("read_file", {"path": "parcels.py"}), ("plan_feature", plan),
        run(before), write(UPDATED, ORIGINAL, "parcels.py"), run(after), run(before),
        "Tests passed.", verdict(packets)])
    assert result["status"] == "completed" and packets, (answer, result["error"])
    assert [o["passed"] for o in packets[0]["observations"]] == [True, True]
    assert packets[0]["tests"][0]["passed"] == 1


@pytest.mark.parametrize("body,passed,accept", [
    (OLD + EMPTY, 1, True),
    (OLD + EMPTY.replace("factors=[]", "()"), 1, True),
    (OLD + EMPTY.replace("4, factors=[]", "n=4, factors={}"), 1, True),
    (OLD + EMPTY.replace("4, factors=[]", "5, factors=[]"), 1, False),
    (OLD + EMPTY.replace("4, factors=[]", "source(), factors=[]"), 1, False),
    (OLD.replace("weight(4)", "weight(True)") + EMPTY.replace("weight(4,", "weight(1,"), 1, False),
    (OLD.replace("weight(4)", "weight(4, None)") + EMPTY, 1, False),
    (OLD + EMPTY.replace("), 0)", "), 4.0)"), 1, False),
    (OLD + EMPTY.replace("), 0)", "), other())"), 1, False),
    (OLD + EMPTY.replace("self.assertEqual", "if False: self.assertEqual"), 1, False),
    (OLD + EMPTY + "        yield 1\n", 1, False),
    (OLD + EMPTY.replace("self.assertEqual", "self.assertNotEqual"), 1, False),
    (OLD + EMPTY.replace("self.assertEqual", "print"), 1, False),
    (OLD + "    def test_other(self):\n" + EMPTY, 2, False),
    (OLD + "    @unittest.skip('unused')\n    def test_other(self):\n" + OLD + EMPTY, 1, False),
    (OLD + EMPTY, 2, False),
    (OLD + EMPTY, 0, False),
])
def test_direct_contrast_scope(tmp_path, body, passed, accept):
    (tmp_path / "parcels.py").write_text(UPDATED)
    (tmp_path / "test_weight.py").write_text(HEADER + body)
    test = {"paths": ["test_weight.py"], "runner": "unittest", "passed": passed}
    gap = evidence_gap(FileTools(tmp_path, None), test, ["parcels.py"], "", baseline_options=PRIOR)
    assert (not gap) is accept, gap
    assert python_coverage(tmp_path, "", ["parcels.py"], test["paths"], baseline_options=PRIOR)
    if accept:
        optimized = {**test, **runner_scope(["python", "-O", "-m", "unittest"], test["paths"])}
        assert evidence_gap(FileTools(tmp_path, None), optimized, ["parcels.py"], "", baseline_options=PRIOR)


def test_pytest_selector_and_other_options_stay_scoped(tmp_path):
    product = tmp_path / "parcels.py"
    product.write_text(UPDATED)
    (tmp_path / "test_weight.py").write_text(
        "from parcels import weight\n"
        "def test_one():\n    assert weight(4) == 4\n"
        "def test_both():\n    assert weight(4) == 4\n    assert 0 == weight(4, [])\n")
    files = FileTools(tmp_path, None)

    def gap(method):
        test = {"paths": ["test_weight.py::" + method], "runner": "pytest", "passed": 1}
        return evidence_gap(files, test, ["parcels.py"], "", baseline_options=PRIOR)

    assert "opt-in" in gap("test_one")
    assert not gap("test_both")
    product.write_text(UPDATED.replace("factors=None", "factors=None, offset=None"))
    assert "weight(offset)" in gap("test_both")
    product.write_text(UPDATED.replace("factors=None", "factors=()"))
    assert "opt-in" in gap("test_both")
