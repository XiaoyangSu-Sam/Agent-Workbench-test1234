"""Focused verification uses real workspace files, normal approvals and goal receipts."""
import asyncio
from pathlib import Path

import pytest

from agent_harness import delivery
from agent_harness.errors import HarnessError
from agent_harness.tests.test_goal_delivery import attach, call


VERIFY = "verify_goal_project"
ONE = {"test_files": ["test_total.py"]}
OTHER = {"test_files": ["test_extra.py"]}


def verify(tools, args):
    return asyncio.run(tools.call(VERIFY, args))


def project(root):
    (root / "total.py").write_text("def total(a, b): return a\n")
    (root / "test_total.py").write_text(
        "import unittest\nfrom total import total\nclass Totals(unittest.TestCase):\n"
        "    def test_sum(self): self.assertEqual(total(4, 3), 7)\n")
    (root / "test_extra.py").write_text(
        "import unittest\nclass Extra(unittest.TestCase):\n    def test_extra(self): self.fail()\n")


def test_focused_unittest_approval_receipt_and_later_full_failure(settings, skills):
    project(settings.workspace)
    goal, tools = attach(settings, skills, "local")
    request = ["Fix total.py. Run all affected tests, skip the full suite."]
    goal.bind_request(request, True)
    (settings.workspace / "total.py").write_text("def total(a, b): return a + b\n")
    entry = tools.entries[VERIFY]
    shown = entry["approval_context"](ONE)
    assert shown["argv"] == [settings.execution.python(), "-m", "unittest", "-q", "test_total.py"]
    entry["approve_once"](ONE, "a", "run", "call")
    receipt = verify(tools, ONE)["receipt"]
    assert receipt["status"] == "passed" and receipt["passed_tests"] == 1
    assert receipt["approval_id"] == "a" and receipt["revision"] == shown["revision"]
    assert receipt["test_files"] == ONE["test_files"] and goal.completion()[0]
    release, _ = attach(settings, skills, "delivery")
    release.bind_request(request, False)
    assert "verification" not in release.summary()
    resumed, _ = attach(settings, skills, "local")
    resumed.bind_request(request, False)
    assert resumed.summary()["verification"]["test_files"] == ONE["test_files"]
    resumed.bind_request([*request, "Also cover negative inputs."], False)
    assert not resumed.completion()[0]
    assert "discover" in entry["approval_context"]({})["argv"]
    assert not call(tools, VERIFY)["ok"] and not goal.completion()[0]
    with pytest.raises(HarnessError, match="unsuccessful"):
        verify(tools, ONE)


def test_focused_pytest_keeps_coverage_and_failed_file_scope(settings, skills):
    root = settings.workspace
    project(root)
    (root / "test_extra.py").write_text("def test_extra(): assert 2 + 3 == 5\n")
    goal, tools = attach(settings, skills, "local")
    goal.bind_request(["Fix total.py."], True)
    (root / "total.py").write_text("def total(a, b): return a + b\n")
    assert tools.entries[VERIFY]["approval_context"](OTHER)["argv"][1:] == [
        "-m", "pytest", "--verbosity=-1", "--color=no", "test_extra.py",
    ]
    receipt = verify(tools, OTHER)["receipt"]
    assert receipt["exit_code"] == 0 and receipt["status"] == "failed" and "total.py" in receipt["detail"]
    with pytest.raises(HarnessError, match="unsuccessful"):
        verify(tools, ONE)
    assert not goal.completion()[0]
    assert verify(tools, {"test_files": ["test_extra.py", "test_total.py"]})["ok"]
    assert goal.completion()[0]


def test_focus_is_bound_to_the_previewed_paths_and_revision(settings, skills):
    project(settings.workspace)
    goal, tools = attach(settings, skills, "local")
    entry = tools.entries[VERIFY]
    entry["approval_context"](ONE)
    with pytest.raises(HarnessError):
        entry["approve_once"](OTHER, "a", "run", "call")
    for substituted in (OTHER, ONE):
        entry["approval_context"](ONE)
        entry["approve_once"](ONE, "a", "run", "call")
        if substituted == ONE:
            (settings.workspace / "total.py").write_text("def total(a, b): return a + b\n")
        with pytest.raises(HarnessError) as error:
            verify(tools, substituted)
        assert error.value.code == "delivery_revision_changed"
    assert not goal.summary()["receipts"]


def test_focus_rejects_non_file_operands_and_fixed_pipelines(settings, skills, monkeypatch):
    project(settings.workspace)
    goal, tools = attach(settings, skills, "local")
    for path in ("../test_one.py", "sub/../test_one.py", "/test_one.py", "D:/test_one.py",
                 r"\\host\share\test_one.py", "-k", "@test_cases.py", "test_total.py::case", "total.py"):
        with pytest.raises(HarnessError):
            tools.validate(VERIFY, {"test_files": [path]})
    for args in ({"test_files": []}, {"test_files": ["test_total.py"] * 2},
                 {**ONE, "argv": ["other"]}, {**ONE, "cwd": ".."}):
        with pytest.raises(HarnessError):
            tools.validate(VERIFY, args)
    with pytest.raises(HarnessError):
        verify(tools, {"test_files": ["test_missing.py"]})
    _, release = attach(settings, skills, "delivery")
    monkeypatch.setattr(delivery, "project_config", lambda *_: {"verify": ["{python}", "-m", "pytest"]})
    _, configured = attach(settings, skills, "local")
    for registry in (release, configured):
        assert "test_files" not in registry.entries[VERIFY]["schema"]["properties"]
        with pytest.raises(HarnessError):
            registry.validate(VERIFY, ONE)
    with pytest.raises(HarnessError, match="configured"):
        verify(tools, ONE)
    assert not goal.summary()["receipts"]


def test_focus_respects_named_tests_and_cross_directory_project_requirements(settings, skills):
    root = settings.workspace
    project(root)
    goal, tools = attach(settings, skills, "local")
    preview = tools.entries[VERIFY]["approval_context"]
    for instruction in ("Run the entire regression suite.", "Run all tests.", "运行全部测试。",
                        "Check test_total.py and test_extra.py."):
        goal.bind_request([instruction], True)
        with pytest.raises(HarnessError):
            preview(ONE)
    (root / "service").mkdir()
    (root / "service/AGENTS.md").write_text("Always run test_extra.py.")
    (root / "AGENTS.md").write_text("Run affected tests.")
    goal, tools = attach(settings, skills, "local", goal="service")
    goal.bind_request(["Check the totals. Do not run the full suite. 不跑全量测试。"], True)
    assert tools.entries[VERIFY]["approval_context"](ONE)["argv"][-1] == "test_total.py"
    (root / "service/prices.py").write_text("price = 4\n")
    with pytest.raises(HarnessError, match="named"):
        tools.entries[VERIFY]["approval_context"](ONE)
    (root / "AGENTS.md").write_text("Run the full suite.")
    goal, tools = attach(settings, skills, "local", goal="root")
    goal.bind_request(["Check the totals."], True)
    with pytest.raises(HarnessError, match="scope"):
        tools.entries[VERIFY]["approval_context"](ONE)


def test_local_focus_distinguishes_conditional_and_negated_suite_requests(settings, skills):
    project(settings.workspace)
    (settings.workspace / "AGENTS.md").write_text(
        "For releases only, run the full suite. For small changes, use focused checks.")
    goal, tools = attach(settings, skills, "local")
    preview = tools.entries[VERIFY]["approval_context"]
    for request in ("Check the affected files.", "只做变更范围内的测试，不需要跑完整测试。",
                    "Avoid running the whole suite.", "Check all affected tests."):
        goal.bind_request([request], True)
        assert preview(ONE)["argv"][-1] == "test_total.py"
    goal.bind_request(["Prepare the release."], True)
    with pytest.raises(HarnessError, match="scope"):
        preview(ONE)


@pytest.mark.parametrize("condition", ["releases and schema migrations", "schema migrations and releases"])
def test_mixed_project_gate_cannot_be_discarded_as_release_only(condition):
    with pytest.raises(HarnessError, match="scope"):
        delivery.check_selection(f"Run the entire suite for {condition}.", set(), directory=Path("."))
