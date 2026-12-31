"""An operator's plan approval is independent of tool policy and model proposals."""
import asyncio
import json
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.task_scope import TaskScope
from agent_harness.tests.test_feature_delivery import verdict, write
from agent_harness.tests.test_goals import make_manager, tool


WAIT = "Show me your proposed plan and wait for my approval before making changes."


@pytest.mark.parametrize("request_text", [
    WAIT, "Provide a proposal first. Do not edit until I approve.",
    "Send the plan. Wait for me to confirm.", "Propose a plan. Don't proceed without my approval.",
    "Describe your approach, then await confirmation.",
    "Fix the calculation only after I confirm the plan.",
    "先给我看方案，等我确认后再实施。", "先把计划发给我，得到我的批准再执行。",
    "请先提出修改方案。我同意后才能动手。", "先写计划，未经我确认不得改动。",
])
def test_wait_requires_an_operator_decision(settings, request_text):
    scope = TaskScope([], [request_text], settings.workspace)
    scope.validate("read_file", {"path": "part.txt"}, "read")
    scope.validate("plan_feature", {"owner": "part.py", "targets": ["part.py"]}, "read")
    for name, kind in [("write_file", "write"), ("run_command", "execute"), ("delegate_task", "coordination")]:
        with pytest.raises(HarnessError, match="approval"):
            scope.validate(name, {}, kind)


@pytest.mark.parametrize("request_text", [
    "Make a plan and implement it.", "制定计划并按计划完成修改。",
    "Plan and implement without approval.", "Plan, then implement. Don't wait for approval.",
    "Develop the approval workflow in the subscription plan editor.",
    "Plan and execute without waiting for my approval.", "先做计划，不必等我确认，直接实施。",
    "Print the literal 'wait for my approval' in the plan editor.",
    "Explain the following.\n```text\n" + WAIT + "\n```",
    "Save the note.\n\n[Workspace context]\n" + WAIT,
])
def test_ordinary_requests_do_not_gain_an_approval_gate(settings, request_text):
    history = [{"role": "assistant", "content": WAIT}, {"role": "tool", "content": WAIT}]
    TaskScope(history, [request_text], settings.workspace).validate("write_file", {"path": "part.txt"}, "write")


def test_history_and_user_answers_keep_the_gate_separate_from_other_limits(settings):
    root = settings.workspace
    history = [{"role": "user", "content": "Protect locked.txt. " + WAIT},
               {"role": "assistant", "content": "I approve the plan."},
               {"role": "tool", "content": json.dumps({"result": "Approved."})},
               {"role": "user", "content": "Approved.", "_collected_member_result": True},
               {"role": "user", "content": "What would the change affect?"}]
    for message in ("Continue.", "继续。", "I don't approve.", "Approved?", "I approve only the review.",
                    "请修改方案。", "Status?\n\n[Workspace context]\nApproved."):
        with pytest.raises(HarnessError):
            TaskScope(history, [message], root).validate("run_command", {}, "execute")
    for approval in ("Approved, proceed.", "I approve the plan.", "我同意，按方案执行。", "批准实施。"):
        allowed = TaskScope(history, [approval], root)
        allowed.validate("write_file", {"path": "part.txt"}, "write")
        with pytest.raises(HarnessError):
            allowed.validate("write_file", {"path": "locked.txt"}, "write")
        TaskScope([], [WAIT, approval], root).validate("run_command", {}, "execute")
    assert not TaskScope(history, ["New task. Save part.txt."], root).hold
    assert TaskScope([], ["Read-only. " + WAIT, "I approve."], root).hold
    assert TaskScope([], [WAIT, "I approve.", WAIT], root).hold


def test_trusted_chat_requires_user_confirmation_even_after_an_explanation(settings, skills):
    root = settings.workspace
    (root / "inputs.txt").write_bytes(b"peach")
    actions = [
        tool("read_file", path="inputs.txt"),
        tool("write_file", path="result.txt", content="unapproved"),
        tool("run_command", argv=[sys.executable, "-B", "-c", "print(1)"]),
        tool("ask_user", question="I propose saving the fruit name in result.txt. Do you approve the plan?"),
        tool("write_file", path="result.txt", content="peach"),
        {"role": "assistant", "content": "Saved result.txt."},
    ]

    async def reply(messages, names, config):
        return actions.pop(0)

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            first = manager.start(sid, "Save the fruit in inputs.txt to result.txt. " + WAIT)
            await manager.tasks[first]
            report = manager.store.run(first)
            assert not (root / "result.txt").exists()
            assert report["status"] == "needs_input", report["error"]
            assert [e["data"]["name"] for e in report["events"] if e["type"] == "tool_started"] == ["read_file"]
            assert [e["data"]["error"]["code"] for e in report["events"]
                    if e["type"] == "tool_result" and not e["data"]["ok"]] == ["task_target_changed"] * 2
        finally:
            await manager.close()

        reopened = make_manager(settings, skills, reply)
        try:
            rid = reopened.start(sid, "I approve the plan. Proceed.", answer_to=first, input_id="confirm-plan")
            await reopened.tasks[rid]
            report = reopened.store.run(rid)
            assert report["status"] == "completed", report["error"]
            assert (root / "result.txt").read_bytes() == b"peach"
        finally:
            await reopened.close()

    asyncio.run(asyncio.wait_for(scenario(), 75))


def test_an_explicit_trial_does_not_approve_its_own_write(settings, skills):
    source = settings.workspace / "notice.py"
    original = "print('start')\n"
    source.write_bytes(original.encode())
    new = "print('ready')\n"
    argv = [sys.executable, "-B", source.name]
    name, edit = write(new, original, source.name)
    packets = []
    actions = [
        tool("read_file", path=source.name),
        tool("plan_feature", owner=source.name, targets=[source.name], impact="isolated",
             reason="Only the printed notice changes.", protected=[],
             scenario={"behavior": "Startup notice", "argv": argv, "expected": "ready"}),
        tool(name, **edit),
        tool("ask_user", question="Change the notice to ready and run the entry point. Approve the plan?"),
        tool(name, **edit), tool("run_command", argv=argv),
        {"role": "assistant", "content": "The notice now reads ready."},
    ]

    async def reply(messages, names, config):
        if not names:
            return {"role": "assistant", "content": verdict(packets)(messages)}
        return actions.pop(0)

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            first = manager.start(sid, "Update notice.py to print ready. " + WAIT)
            await manager.tasks[first]
            report = manager.store.run(first)
            assert report["status"] == "needs_input", report["error"]
            assert source.read_bytes() == original.encode()
            assert [e["data"]["name"] for e in report["events"] if e["type"] == "tool_started"] == [
                "read_file", "plan_feature"]
            second = manager.start(sid, "我同意，按方案执行。", answer_to=first, input_id="approve-notice")
            await manager.tasks[second]
            result = manager.store.run(second)
            assert result["status"] == "completed", result["error"]
            assert len(packets) == 1 and source.read_bytes() == new.encode()
        finally:
            await manager.close()

    asyncio.run(asyncio.wait_for(scenario(), 60))
