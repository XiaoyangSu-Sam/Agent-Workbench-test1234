"""Only clearly requested edits should become required file changes."""
import asyncio
import hashlib
from pathlib import Path

import pytest

from agent_harness.runtime.coding_evidence import implementation_targets
from agent_harness.tests.test_goal_continuity import goal_data
from agent_harness.tests.test_goals import make_manager, tool


@pytest.mark.parametrize("request_text, expected", [
    ("请在 layout.py 加一个方法，依赖 spacing.py 的换算，不要复制数据或修改 spacing.py。", {"layout.py"}),
    ("禁止重做或改动 spacing.py，随后在 layout.py 中添加布局入口。", {"layout.py"}),
    ("在 layout.py 和 labels.py 中新增功能；spacing.py 保持原样。", {"layout.py", "labels.py"}),
    ("请修改 layout.py、labels.py，不能更新 spacing.py 或 options.py。", {"layout.py", "labels.py"}),
    ("Add a wrapper in layout.py without replacing the data or modifying spacing.py.", {"layout.py"}),
    ("Do not replace or edit spacing.py. Update layout.py and labels.py.", {"layout.py", "labels.py"}),
    ("spacing.py must not be changed. layout.py must be updated.", {"layout.py"}),
    ("更新 layout.py；spacing.py 不得修改，labels.py 需要更新。", {"layout.py", "labels.py"}),
    ("Fix both layout.py and labels.py without modifying spacing.py.", {"layout.py", "labels.py"}),
    ("Update layout.py, labels.py and colors.py based on palette.py.", {"layout.py", "labels.py", "colors.py"}),
    ("Read spacing.py then fix layout.py. Examples live in samples.py.", {"layout.py"}),
    ("Use spacing.py to implement the grid in layout.py.", {"layout.py"}),
    ("Fix layout.py to match the behavior of spacing.py.", {"layout.py"}),
    ("Update layout.py, spacing.py must remain unchanged.", {"layout.py"}),
    ("修改 layout.py，spacing.py 不得改动。", {"layout.py"}),
    ("不要在 spacing.py 中新增实现，改在 layout.py 里添加。",
     {"layout.py"}),
    ("layout.py and labels.py must be updated. Leave spacing.py alone.", {"layout.py", "labels.py"}),
    ("Implement formatting using the helper in spacing.py.", set()),
    ("The example in reference.py illustrates a change in spacing.py.", set()),
    ("Update layout.py and add tests in test_layout.py.", {"layout.py"}),
    ("In layout.py, add a helper. Do not edit spacing.py or change rules.py.", {"layout.py"}),
    ("在 spacing.py 的基础上修改 layout.py，不要改动前者。", {"layout.py"}),
    ("不要修改 spacing.py 或改动 rules.py。请在 layout.py 中新增方法。", {"layout.py"}),
    ("Update layout.py, spacing.py supplies the input values.", {"layout.py"}),
    ("修改 layout.py，spacing.py 只是引用。", {"layout.py"}),
])
def test_explicit_edit_objects(request_text, expected):
    assert implementation_targets(request_text) == {Path(name) for name in expected}


def test_goal_reuses_a_protected_dependency_across_rounds(settings, skills):
    settings.execution.max_steps = 3
    source = b"from spacing import width\ndef span(n):\n    return n\n"
    dependency = b"def width(n):\n    return n * 3\n"
    root = settings.workspace
    (root / "layout.py").write_bytes(source)
    (root / "spacing.py").write_bytes(dependency)
    (root / "test_layout.py").write_text(
        "import unittest\nfrom layout import span\n"
        "class Grid(unittest.TestCase):\n"
        "    def test_span(self): self.assertEqual(span(3), 9)\n")
    actions = [
        tool("read_file", path="layout.py"),
        tool("edit_file", path="layout.py", old_text="return n", new_text="return width(n)",
             expected_sha256=hashlib.sha256(source).hexdigest()),
        tool("verify_goal_project"),
        tool("update_goal", status="complete", reason="The grid test passed.", result="9"),
    ]
    states = []

    async def reply(messages, names, config):
        states.append(goal_data(messages))
        return actions.pop(0) if actions else tool("update_goal", status="blocked", reason="Check the receipt.")

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            request = "请在 layout.py 中修复 span，必须调用现有的 spacing.width，不能重复实现或改动 spacing.py。"
            rid = (await manager.goals.handle(sid, "/goal --local " + request))["run_id"]
            await manager.tasks[rid]
            results = manager.store.tool_results(rid)
            receipt, = [r["result"]["receipt"] for r in results if r["name"] == "verify_goal_project"]
            assert receipt["exit_code"] == 0 and receipt["passed_tests"] == 1
            assert (root / "spacing.py").read_bytes() == dependency
            assert receipt["status"] == "passed", receipt["detail"]
            assert states[3]["rounds"] == 2 and states[3]["delivery"]["ready"]
            assert states[3]["delivery"]["verification"]["id"] == receipt["id"]
            assert states[3]["objective"] == request
            assert manager.store.session(sid)["messages"][-1]["content"] == "9"
        finally:
            await manager.close()

    asyncio.run(asyncio.wait_for(scenario(), 45))
