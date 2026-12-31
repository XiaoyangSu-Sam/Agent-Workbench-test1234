"""Use the normal Goal dispatcher, local interpreter and actual workspace tests."""
import asyncio
import hashlib
from pathlib import Path
import sys

import pytest

from agent_harness.runtime.python_checks import python_coverage
from agent_harness.tests.test_goal_continuity import goal_data
from agent_harness.tests.test_goal_delivery import attach, call
from agent_harness.tests.test_goals import make_manager, tool


ORIGINAL = b"def duration(beats):\n    return beats\n"
TESTS = """import unittest
from chime import duration

class Timing(unittest.TestCase):
    def test_pair(self):
        self.assertEqual(duration(2), 8)

    def test_silence(self):
        self.assertEqual(duration(0), 0)
"""
DISPLAY = """from chime import duration as seconds
sample = 3
print(seconds(sample))
print(seconds(5))
"""
CAPTURE = """import contextlib
import importlib
import io
import unittest
import recital as performance

class Output(unittest.TestCase):
    def test_lines(self):
        target = io.StringIO()
        with contextlib.redirect_stdout(target):
            importlib.reload(performance)
        self.assertEqual(target.getvalue().splitlines(), ['12', '20'])
"""


def exercise(settings, skills, steps):
    settings.execution.max_steps = 3
    (settings.workspace / "chime.py").write_bytes(ORIGINAL)
    (settings.workspace / "test_timing.py").write_text(TESTS)
    actions = [tool("read_file", path="chime.py"),
               tool("edit_file", path="chime.py", old_text="return beats", new_text="return beats * 4",
                    expected_sha256=hashlib.sha256(ORIGINAL).hexdigest()),
               tool("verify_goal_project"), *steps, tool("update_goal", status="complete",
                    reason="The duration checks passed.", result="12\n20")]
    states = []

    async def respond(messages, names, config):
        states.append(goal_data(messages))
        if actions:
            return actions.pop(0)
        return tool("update_goal", status="blocked", reason="Review the missing evidence.")

    async def scenario():
        manager = make_manager(settings, skills, respond)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            goal = await manager.goals.handle(sid, "/goal --local Fix duration in chime.py for a four-second beat. "
                                                 "Show the durations for three and five beats.")
            rid = goal["run_id"]
            await manager.tasks[rid]
            results = manager.store.tool_results(rid)
            receipts = [r["result"]["receipt"] for r in results if r["name"] == "verify_goal_project"]
            assert receipts[0]["status"] == "passed" and receipts[0]["passed_tests"] == 2
            return results, receipts, states, manager.store.session(sid)["messages"][-1]
        finally:
            await manager.close()

    return asyncio.run(asyncio.wait_for(scenario(), 55))


def test_executed_display_then_captured_output_at_a_new_revision(settings, skills):
    results, receipts, states, last = exercise(settings, skills, [
        tool("write_file", path="recital.py", content=DISPLAY),
        tool("run_python_script", path="recital.py"),
        tool("verify_goal_project"),
        tool("write_file", path="test_output.py", content=CAPTURE),
        tool("verify_goal_project"),
    ])
    assert results[4]["result"]["stdout"].splitlines() == ["12", "20"]
    assert len({r["revision"] for r in receipts}) == 3
    assert [r["passed_tests"] for r in receipts] == [2, 2, 3]
    assert [r["detail"] for r in receipts if r["status"] != "passed"] == []
    assert states[6]["delivery"]["ready"] and states[8]["delivery"]["ready"]
    assert last["role"] == "assistant" and last["content"] == "12\n20"


def test_existing_code_can_show_a_result_without_an_added_file_or_duplicate_tests(settings, skills):
    results, receipts, states, last = exercise(settings, skills, [
        tool("run_command", argv=[sys.executable, "-B", "-c",
             "from chime import duration\nprint(duration(3))\nprint(duration(5))"]),
    ])
    assert results[3]["result"]["stdout"].splitlines() == ["12", "20"]
    assert len(receipts) == 1 and states[-1]["delivery"]["verification"]["id"] == receipts[0]["id"]
    assert last["content"] == "12\n20"


def test_only_a_current_execution_can_confirm_an_untested_display(settings, skills):
    root = settings.workspace
    (root / "chime.py").write_bytes(ORIGINAL)
    (root / "test_timing.py").write_text(TESTS)
    delivery, tools = attach(settings, skills, scope="local")
    delivery.bind_request(["Fix chime.py."], True)
    (root / "chime.py").write_text("def duration(beats): return beats * 4\n")
    script = root / "recital.py"
    script.write_text(DISPLAY)
    assert asyncio.run(tools.call("run_python_script", {"path": script.name}))["ok"]
    script.write_text(DISPLAY.replace("sample = 3", "sample = 6"))
    stale = call(tools, "verify_goal_project")
    assert stale["exit_code"] == 0 and not delivery.completion()[0]
    assert "recital.py" in stale["receipt"]["detail"] and "run_python_script" in stale["receipt"]["detail"]
    assert asyncio.run(tools.call("run_python_script", {"path": script.name}))["ok"]
    assert call(tools, "verify_goal_project")["ok"] and delivery.completion()[0]
    script.write_text("from chime import duration\nprint('24')\n")
    assert asyncio.run(tools.call("run_python_script", {"path": script.name}))["ok"]
    constant = call(tools, "verify_goal_project")
    assert constant["exit_code"] == 0 and not constant["ok"] and not delivery.completion()[0]


@pytest.mark.parametrize("case", ["no-owner", "empty", "other-buffer", "unselected", "optimized",
                                  "unreached", "echo", "wrong-module", "uncollected"])
def test_capture_cannot_supply_missing_evidence(tmp_path, case):
    (tmp_path / "chime.py").write_text("def duration(beats): return beats * 4\n")
    (tmp_path / "recital.py").write_text(DISPLAY if case != "echo" else "print('12')\nprint('20')\n")
    tests = TESTS
    if case in {"no-owner", "uncollected"}:
        tests = TESTS.replace("duration(2)", "8").replace("duration(0)", "0")
        if case == "uncollected":
            tests += "def test_free(): assert duration(2) == 8\n"
    (tmp_path / "test_timing.py").write_text(tests)
    script = CAPTURE
    if case == "empty":
        script = script.replace("['12', '20']", "[]")
    if case == "other-buffer":
        script = script.replace("target.getvalue()", "other.getvalue()")
    if case == "unreached":
        script = script.replace("target =", "return\n        target =")
    if case == "wrong-module":
        script = script.replace("import recital", "import chime")
    (tmp_path / "test_output.py").write_text(script)
    paths = ["test_timing.py"] + ([] if case == "unselected" else ["test_output.py"])
    run = {"paths": paths, "runner": "unittest", "passed": len(paths) + 1, "optimized": case == "optimized"}
    problem = python_coverage(tmp_path, "", {Path("chime.py"), Path("recital.py")}, paths,
                              runs=[run], passed=run["passed"], examples={Path("recital.py"): False})
    assert "recital.py" in problem
    if case == "no-owner":
        assert "chime.py" in problem


def test_literal_wrappers_on_default_and_keyword_calls_with_local_capture(settings, skills):
    root = settings.workspace
    (root / "trail.py").write_text("def route(stops): return stops[0]\n")
    checks = root / "test_route.py"
    checks.write_text("""import unittest
from trail import route

class Routes(unittest.TestCase):
    def test_direction(self):
        self.assertEqual(route(['A', 'B']), 'A/B')
        self.assertEqual(route(['A', 'B'], backwards=True), 'B/A')
""")
    delivery, tools = attach(settings, skills, "local")
    delivery.bind_request(["Update trail.py to join stops and support reverse order."], True)
    (root / "trail.py").write_text(
        "def route(stops, backwards=False):\n    return '/'.join(stops[::-1] if backwards else stops)\n")
    assert call(tools, "verify_goal_project")["ok"]
    script = root / "itinerary.py"
    script.write_text("from trail import route\nstops = ['Lake', 'Hill']\n"
                      "print('Out ' + route(stops))\nprint('Back ' + route(stops, backwards=True) + '.')\n")
    shown = asyncio.run(tools.call("run_python_script", {"path": script.name}))
    assert shown["ok"] and shown["stdout"].splitlines() == ["Out Lake/Hill", "Back Hill/Lake."]
    direct = call(tools, "verify_goal_project")["receipt"]
    checks.write_text(checks.read_text() + """
    def test_display(self):
        import contextlib, importlib, io, itinerary
        capture = io.StringIO()
        with contextlib.redirect_stdout(capture):
            importlib.reload(itinerary)
        self.assertEqual(capture.getvalue().splitlines(), ['Out Lake/Hill', 'Back Hill/Lake.'])
""")
    captured = call(tools, "verify_goal_project")["receipt"]
    assert [r["passed_tests"] for r in (direct, captured)] == [1, 2]
    assert direct["revision"] != captured["revision"]
    assert [r["detail"] for r in (direct, captured) if r["status"] != "passed"] == []
    assert delivery.completion()[0]


@pytest.mark.parametrize("expression", ["'value ' + '42'", "duration(4) + duration(2)",
                                        "duration(4) + 2", "duration(4) * 0", "prefix + duration(4)"])
def test_unverified_operations_cannot_be_display_labels(tmp_path, expression):
    (tmp_path / "chime.py").write_text("def duration(beats): return beats * 4\n")
    (tmp_path / "test_timing.py").write_text(TESTS)
    (tmp_path / "recital.py").write_text(f"from chime import duration\nprefix = 'time '\nprint({expression})\n")
    run = {"runner": "unittest", "paths": ["test_timing.py"], "passed": 2}
    gap = python_coverage(tmp_path, "", {Path("chime.py"), Path("recital.py")}, run["paths"],
                          runs=[run], passed=2, examples={Path("recital.py"): True})
    assert "recital.py" in gap
