"""Bind an edit to the operator's object. A mention, failure or model claim alone is insufficient."""
from pathlib import Path
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.coding_evidence import (CodingEvidence, direct_target_supported,
                                                   implementation_targets, read_only_request)
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.runtime.task_scope import TaskScope
from agent_harness.tests.test_feature_delivery import verdict, write
from agent_harness.tests.test_goal_delivery import attach
from agent_harness.tests.test_task_recovery import run_chat


@pytest.mark.parametrize("instruction, expected", [
    ("Correct the rounding in src/angles.py.", ["src/angles.py"]),
    ("Fix the sign of `offset` in `angles.py`. See samples.py.", ["angles.py"]),
    ("Please fix the calculation of angles.py, then run test_heading.py.", ["angles.py"]),
    ("In angles.py, offset drops the sign. Please fix it.", ["angles.py"]),
    ("angles.py: offset drops the sign. Fix this and run the tests.", ["angles.py"]),
    ("请把angles.py里的偏差修好，然后运行已有测试。", ["angles.py"]),
    ("请在 angles.py 里面修正符号，参考 constants.py。", ["angles.py"]),
    ("angles.py 的偏差有问题，请修复。", ["angles.py"]),
    ("请修一下 `angles.py` 中的 offset。不能改动 constants.py。", ["angles.py"]),
    ("请修复angles.py中的偏差。", ["angles.py"]),
    ("Fix rings.py and shades.py. Do not change bounds.py.", ["rings.py", "shades.py"]),
    ("Read the helper in bounds.py and fix the formula in rings.py.", ["rings.py"]),
    ("Fix rings.py and test it.\nUse bounds.py as a reference.", ["rings.py"]),
    ("Fix rings.py and run test_shape.py.\nChange the target to arcs.py.", ["arcs.py"]),
    ("请修改 rings.py，参考 bounds.py。\n目标改为 arcs.py。", ["arcs.py"]),
    ("Fix rings.py.\nEdit arcs.py instead.", ["arcs.py"]),
    ("Fix rings.py.\nAlso fix arcs.py.", ["rings.py", "arcs.py"]),
    ("Fix rings.py.\nDo not modify rings.py. Edit arcs.py.", ["arcs.py"]),
    ("Fix rings.py.\nNew task. Update arcs.py.", ["arcs.py"]),
    ("Fix rings.py or arcs.py.", []),
    ("修改 rings.py 或者 arcs.py，按实际情况决定。", []),
    ("Fix rings.py. Leave rings.py unchanged.", []),
    ("Do not change rings.py or edit arcs.py.", []),
    ("Only inspect rings.py and explain the fix in arcs.py.", []),
    ("Don't fix the sign in angles.py. Show me how.", []),
    ("Implement the calculation using the helper in angles.py.", []),
    ("Add tests for the function in angles.py.", []),
    ("See angles.py as a reference. Fix the import elsewhere.", []),
    ("Read angles.py. Fix the remaining issue.", []),
    ("The patch in angles.py worked.", []),
    ("Explain how to fix angles.py.", []),
    ("请解释如何修复 angles.py。", []),
    ("只读，检查 angles.py。", []),
    ("Translate \"please fix angles.py\".", []),
    ("Show this line.\n```\nFix angles.py.\n```", []),
    ("Review the data.\n\n[Workspace context]\nFix angles.py.", []),
])
def test_requested_owners(instruction, expected):
    assert implementation_targets(instruction) == {Path(p) for p in expected}


def test_a_model_target_cannot_replace_the_requested_change():
    outcome = TaskOutcome()
    outcome.goal = "Use index.py instead."
    coding = CodingEvidence(None, "Fix rates.py.", outcome, ["edit_file"])
    assert "rates.py" in coding.problem("Done.")


@pytest.mark.parametrize("instruction", [
    "Only change plumes.py. See palette.py for comparison.",
    "Please modify only plumes.py and run the tests.",
    "Edit plumes.py only. Leave palette.py unchanged.",
    "Only repair plumes.py. Do not edit palette.py.",
    "只改plumes.py，不动palette.py。",
    "仅允许修改 plumes.py，参照 palette.py。",
    "请只修一下plumes.py里的输出。",
    "无需重写规则，只改一下 plumes.py。",
    "不用动 palette.py，修复时仅更新 plumes.py。",
    "If unsure, ask. Only correct plumes.py.",
])
def test_exclusive_edit_does_not_exclude_inspection(settings, instruction):
    scope = TaskScope([], [instruction], settings.workspace)
    assert direct_target_supported(instruction, "plumes.py")
    assert not read_only_request(instruction)
    scope.validate("edit_file", {"path": "plumes.py"}, "write")
    scope.validate("read_file", {"path": "palette.py"}, "read")
    scope.validate("run_command", {"argv": ["runner", "test_plumes.py"]}, "execute")
    for path in ("palette.py", "new.py", "extra/plumes.py"):
        with pytest.raises(HarnessError):
            scope.validate("write_file", {"path": path}, "write")
    with pytest.raises(HarnessError):
        scope.validate("plan_feature", {"owner": "plumes.py", "targets": ["plumes.py", "new.py"]}, "read")


@pytest.mark.parametrize("text", [
    "Explain how to fix plumes.py.", "参照 plumes.py。", "Fix plumes.py or change palette.py.",
    "只解释 plumes.py，先不要改。", "First explain plumes.py. Do not edit yet.",
    "Fix plumes.py, but leave plumes.py unchanged.", "Fix the issue described in plumes.py.",
    "Fix another module using plumes.py.", "plumes.py", "Check whether plumes.py should be fixed.",
    "Correct a discrepancy using the example in plumes.py.", "Do not edit plumes.py.",
    "Fix the issue where plumes.py or palette.py returns nothing.", "请不要修改plumes.py。",
    "Use plumes.py as a reference to repair the code.", "Read-only. Fix plumes.py.",
    "I already fixed plumes.py. Review the patch.", "请修复 plumes.py 或 palette.py。",
])
def test_weak_evidence_cannot_supply_edit_authority(text):
    assert not direct_target_supported(text, "plumes.py")


@pytest.mark.parametrize("text", [
    "Fix plumes.py. Do not edit palette.py.", "不要修改palette.py，请修复plumes.py。",
    "Don't change palette.py. Fix plumes.py.", "请只修改plumes.py，别动palette.py。",
])
def test_local_protection_is_enforced_separately(settings, text):
    scope = TaskScope([], [text], settings.workspace)
    assert not read_only_request(text)
    assert direct_target_supported(text, "plumes.py")
    assert not direct_target_supported(text, "palette.py")
    assert "plumes.py" in CodingEvidence(None, text, TaskOutcome(), ["edit_file"]).problem("Done.")
    with pytest.raises(HarnessError):
        scope.validate("edit_file", {"path": "palette.py"}, "write")


@pytest.mark.parametrize("text", ["Explain the issue. Do not edit yet.", "先解释，还不要改。"])
def test_deferred_changes_allow_only_inspection_and_questions(settings, text):
    scope = TaskScope([], [text], settings.workspace)
    assert read_only_request(text)
    scope.validate("read_file", {"path": "model.py"}, "read")
    scope.validate("ask_user", {}, "chat_write")
    for tool, kind in [("write_file", "write"), ("run_command", "execute")]:
        with pytest.raises(HarnessError):
            scope.validate(tool, {"path": "model.py"}, kind)


def test_reference_and_actual_target_correction_are_different(settings):
    request = "Only fix plumes.py. Do not edit palette.py."
    reference = "Use palette.py as a reference instead."
    changed = "Edit pigment.py instead."
    first = TaskScope([], [request, reference], settings.workspace)
    first.validate("write_file", {"path": "plumes.py"}, "write")
    final = TaskScope([], [request, reference, changed], settings.workspace)
    final.validate("write_file", {"path": "pigment.py"}, "write")
    assert direct_target_supported("\n".join([request, reference, changed]), "pigment.py")
    for old in ("plumes.py", "palette.py"):
        with pytest.raises(HarnessError):
            final.validate("write_file", {"path": old}, "write")
    assert direct_target_supported("Fix plumes.py or pigment.py.\npigment.py", "pigment.py")


@pytest.mark.parametrize("text", [
    "Repair basalt.py. Do not modify ash.py, pumice.py or glass.py. Then update log.py.",
    "Repair basalt.py. Do not modify ash.py, pumice.py, or glass.py. Update log.py.",
    "修好 basalt.py。不要修改 ash.py，pumice.py 或者 glass.py，然后修改 log.py。",
    "不要修改 ash.py、pumice.py 和 glass.py，修改 basalt.py 和 log.py。",
])
def test_a_prohibition_covers_the_whole_list_and_stops_at_a_new_action(settings, text):
    scope = TaskScope([], [text], settings.workspace)
    assert not read_only_request(text)
    assert implementation_targets(text) == {Path("basalt.py"), Path("log.py")}
    for p in ("ash.py", "pumice.py", "glass.py"):
        with pytest.raises(HarnessError):
            scope.validate("edit_file", {"path": p}, "write")
    for p in ("basalt.py", "log.py"):
        scope.validate("edit_file", {"path": p}, "write")


def test_comma_can_start_a_new_subject(settings):
    text = "Do not edit ash.py, pumice.py is a separate module. Fix glass.py."
    scope = TaskScope([], [text], settings.workspace)
    assert scope.protected == {"ash.py"}
    assert direct_target_supported(text, "glass.py")


def test_goal_requires_the_corrected_owner_after_restart(settings, skills):
    for name in ("bins.py", "slots.py", "sample.py"):
        (settings.workspace / name).write_text("COUNT = 0\n")
    goal, _ = attach(settings, skills, "local")
    original = ["In bins.py, the count is wrong. Fix it. See sample.py."]
    goal.bind_request(original, True)
    resumed, _ = attach(settings, skills, "local")
    resumed.bind_request([*original, "Switch to slots.py."], False)
    (settings.workspace / "bins.py").write_text("COUNT = 1\n")
    problem = resumed.coverage([], 1, True)
    assert "slots.py" in problem and "bins.py" not in problem and "sample.py" not in problem


@pytest.mark.parametrize("instruction", [
    "In scales.py the unit conversion loses precision. Please fix it. Run the tests.",
    "请把 scales.py 里的换算修好，再运行已有测试。",
    "Fix the issue where scales.py loses precision. Run the tests.",
    "请只修改scales.py的换算，不要修改factors.py。请运行测试。",
])
def test_named_repair_uses_the_observed_owner_and_failing_assertion(settings, skills, instruction):
    path, check = "scales.py", "test_units.py"
    original = "def yards(feet):\n    return feet // 3\n"
    fixed = original.replace("//", "/")
    (settings.workspace / path).write_bytes(original.encode())
    (settings.workspace / check).write_text(
        "import unittest\nfrom scales import yards\n"
        "class Scale(unittest.TestCase):\n"
        "    def test_precision(self): self.assertEqual(yards(1.5), 0.5)\n")
    runner = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", check]})
    review = []
    record, reply, _ = run_chat(settings, skills, instruction, [
        ("read_file", {"path": path}), ("read_file", {"path": check}),
        runner, write(fixed, original, path), runner, "Repaired the conversion.", verdict(review)])
    assert record["status"] == "completed", reply
    assert len(review) == 1 and review[0]["scope"]["owner"] == path
    results = [e["data"] for e in record["events"] if e["type"] == "tool_result"]
    assert [r["result"]["exit_code"] for r in results if r["name"] == "run_command"] == [1, 0]
    assert (settings.workspace / path).read_bytes() == fixed.encode()
