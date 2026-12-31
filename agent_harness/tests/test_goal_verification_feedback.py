"""Verification feedback follows the current receipt across checkpoints and restarts."""
import asyncio
import hashlib
import json

import pytest

from agent_harness.delivery import runner_problem
from agent_harness.tests.test_goal_continuity import goal_data
from agent_harness.tests.test_goal_delivery import attach, call
from agent_harness.tests.test_goals import make_manager, tool


@pytest.mark.parametrize("case", ["cross-round", "same-round", "independent-blocker"])
def test_repair_replaces_only_live_verification_feedback(settings, skills, case):
    settings.execution.max_steps = 5 if case == "same-round" else 3
    source = b"def balance(incoming, outgoing):\n    return incoming\n"
    (settings.workspace / "ledger.py").write_bytes(source)
    (settings.workspace / "test_ledger.py").write_text(
        "import unittest\nfrom ledger import balance\n"
        "class Ledger(unittest.TestCase):\n"
        "    def test_debit(self): self.assertEqual(balance(8, 2), 6)\n"
        "    def test_overdrawn(self): self.assertEqual(balance(3, 9), -6)\n"
        "    def test_unchanged(self): self.assertEqual(balance(5, 0), 5)\n")
    objective = "Fix balance in ledger.py. Keep the existing tests unchanged and report the checked result."
    states = []
    independent = case == "independent-blocker"

    async def scenario():
        waiting = asyncio.Event()

        async def respond(messages, names, config):
            state = goal_data(messages)
            states.append(state)
            if len(states) in {1, 5}:
                return tool("verify_goal_project")
            if len(states) == 2:
                # The same text can have a different source. Never clear by string matching.
                if independent:
                    return tool("update_goal", status="blocked", reason=state["delivery"]["verification"]["detail"])
                return tool("update_goal", status="complete", reason="Premature.", result="Do not deliver.")
            if len(states) == 3:
                return tool("read_file", path="ledger.py")
            if len(states) == 4:
                return tool("edit_file", path="ledger.py", old_text="return incoming",
                            new_text="return incoming - outgoing", expected_sha256=hashlib.sha256(source).hexdigest())
            waiting.set()
            await asyncio.Event().wait()

        manager = make_manager(settings, skills, respond)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = (await manager.goals.handle(sid, "/goal --local " + objective))["run_id"]
            while not waiting.is_set():
                assert not manager.tasks[rid].done(), manager.store.run(rid)["error"]
                await asyncio.sleep(.02)
            assert not any(e["type"] == "assistant" for e in manager.store.run(rid)["events"])
        finally:
            await manager.close()

        async def finish(messages, names, config):
            states.append(goal_data(messages))
            return tool("update_goal", status="complete", reason="Balance checked.", result="6 and -6")

        recovered = make_manager(settings, skills, finish)
        try:
            await recovered.goals.recover()
            await recovered.tasks[rid]
            results = recovered.store.tool_results(rid)
            failed, passed = [row["result"] for row in results if row["name"] == "verify_goal_project"]
            detail = failed["receipt"]["detail"]
            assert failed["exit_code"] == 1 and failed["receipt"]["status"] == "failed"
            assert "Ran 3 tests" in failed["stderr"] and "FAILED (failures=2)" in failed["stderr"]
            assert states[2]["delivery"]["verification"]["id"] == failed["receipt"]["id"]
            assert states[4]["previous_failure_for_diagnosis"]["receipt"] == failed["receipt"]["id"]
            assert states[4]["delivery"]["verification"] is None
            if not independent:
                assert results[1]["result"]["recorded"] is False and results[1]["result"]["receipt_check"] == detail
            assert passed["receipt"]["passed_tests"] == 3 and passed["receipt"]["status"] == "passed"
            assert passed["receipt"]["revision"] != failed["receipt"]["revision"]
            assert states[5]["rounds"] == 2 and len(states) == 7
            for state in states[5:]:
                assert state["objective"] == objective and state["delivery"]["ready"]
                assert state["delivery"]["verification"]["id"] == passed["receipt"]["id"]
                assert state["reason"] == (detail if independent else "")
                assert "previous_failure_for_diagnosis" not in state
                assert detail not in state.get("proposed_step", "")
            assert recovered.store.session(sid)["messages"][-1]["content"] == "6 and -6"
            assert "exit code 1" in detail and "Ran 3 tests" in detail and "failures=2" in detail
            assert "test_debit" not in detail and failed["receipt"]["passed_tests"] is None
        finally:
            await recovered.close()

    asyncio.run(asyncio.wait_for(scenario(), 45))


def test_empty_and_skipped_unittest_runs_remain_unverified(settings, skills):
    test = settings.workspace / "test_queue.py"
    base = "import unittest\nclass Queue(unittest.TestCase):\n"
    test.write_text(base + "    pass\n")
    delivery, tools = attach(settings, skills, scope="local")
    empty = call(tools, "verify_goal_project")
    assert not empty["ok"] and not delivery.completion()[0]
    assert "no tests" in empty["receipt"]["detail"].lower()
    test.write_text(base + "    @unittest.skip('private-label')\n    def test_capacity(self): self.fail()\n")
    skipped = call(tools, "verify_goal_project")
    assert not skipped["ok"] and not delivery.completion()[0] and skipped["exit_code"] == 0
    assert "exit code 0" in skipped["receipt"]["detail"] and "passing" in skipped["receipt"]["detail"]
    assert "private-label" not in json.dumps(skipped["receipt"])


def test_runner_diagnostics_use_only_complete_terminal_counts():
    result = {"exit_code": 1, "ok": False, "stderr": "private-label\r\nRan 4 tests in 0.012s\r\n\r\n"
              "FAILED (failures=1, errors=1, skipped=1)\r\n", "stdout": "unrelated private-label"}
    detail = runner_problem("unittest", result)
    assert "failures=1, errors=1, skipped=1" in detail and "private-label" not in detail
    for tail in ("private-label", "Ran 2 tests in 0.1s\n\nFAILED (private-label=2)", result["stderr"] + "extra"):
        message = runner_problem("unittest", {**result, "stderr": tail})
        assert "exit code 1" in message and "private-label" not in message and "FAILED" not in message
    for flag in ("output_incomplete", "output_truncated", "timed_out"):
        message = runner_problem("unittest", {**result, flag: True})
        assert "FAILED" not in message and ("incomplete" in message or "timed out" in message)
    message = runner_problem("pytest", {**result, "stdout": "private-label\n== 2 failed, 4 passed in 0.32s ==\n"})
    assert "exit code 1" in message and "2 failed" in message and "private-label" not in message
    assert "no tests" in runner_problem("pytest", {"exit_code": 5, "stdout": "no tests ran in 0.22s"})
