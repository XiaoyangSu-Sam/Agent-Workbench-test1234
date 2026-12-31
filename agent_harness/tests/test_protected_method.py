"""An invalid trial method can be corrected only against unchanged original bytes."""
import asyncio
import json
import sys

import httpx
import pytest

from agent_harness.errors import HarnessError
from agent_harness.config import ModelConfig
from agent_harness.runtime.manager import RunManager
from agent_harness.runtime.model import ModelClient
from agent_harness.runtime.task_recovery import TaskRecovery
from agent_harness.store import Store
from agent_harness.tests.test_model import response
from agent_harness.runtime.change_receipts import revision, snapshot
from agent_harness.runtime.context import compact_schemas
from agent_harness.runtime.feature_delivery import PROPERTIES, signature
from agent_harness.tests.test_coding_preparation import BASE, CANDIDATE, DRIVER, FLIP, ORIGINAL, PLAN, PROMPT, READ, TEST, Fixture
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_task_recovery import run_chat

WRONG = {**BASE, "argv": [*BASE["argv"][:-1], "mistake"], "expected": "it preserves the input"}
PROBE = DRIVER.replace("else render([7, 8])", "else render([7, 8], reverse=False) if sys.argv[1] == 'mistake' else render([7, 8])")
FAILURE = {"ok": False, "exit_code": 1, "stderr": "TypeError: render() got an unexpected keyword argument 'reverse'\n"}
NARRATIVE = "the original order remains intact"
UNIT = {**BASE, "argv": [sys.executable, "-B", "-m", "unittest", "-v", "test_drawing.Rendering.test_old"],
        "expected": NARRATIVE}


def test_compact_contract_names_actual_literal_and_amendment_requirements():
    tool = {"function": {"name": "plan_feature", "parameters": {"type": "object", "properties": PROPERTIES}}}
    properties = compact_schemas([tool])[0]["function"]["parameters"]["properties"]
    assert "original call" in properties["protected"]["description"]
    for case in [properties["protected"]["items"], properties["scenario"]]:
        assert "literal substring" in case["properties"]["expected"]["description"]
    assert "passing checks" in properties["amendment"]["description"]
    assert set(properties["amendment"]["required"]) == {"receipt", "failed_assumption"}


def test_native_58k_request_includes_original_trial_and_repair_contract(settings, skills):
    settings.execution.max_context_chars = 58000
    settings.models["demo"] = ModelConfig(endpoint="http://fixture", model="offline-script", tool_mode="native")
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=response("The requested change requires a baseline."))

    async def scenario():
        manager = RunManager(settings, Store(settings.state_dir / "runs.sqlite3"), skills,
                             lambda config: ModelClient(config, httpx.MockTransport(handle)))
        try:
            rid = manager.start(manager.create_session()["id"], PROMPT)
            await manager.tasks[rid]
        finally:
            await manager.close()

    asyncio.run(scenario())
    tool = next(t["function"] for t in requests[0]["tools"] if t["function"]["name"] == "plan_feature")
    schema = tool["parameters"]["properties"]
    assert "literal substring" in schema["protected"]["items"]["properties"]["expected"]["description"]
    assert "original call" in schema["protected"]["description"]
    assert "fresh receipt" in schema["amendment"]["description"]


def test_new_command_cannot_clear_an_unrelated_failure():
    failure = TaskRecovery()
    failure.record("run_command", {"argv": ["original"]}, "execute",
                   {"ok": True, "result": dict(FAILURE, attempt_id="unrelated")})
    check = {"phase": "baseline", "passed": True, "corrected_attempt": "other"}
    result = {"ok": True, "result": {"ok": True, "exit_code": 0, "feature_check": check}}
    assert failure.record("run_command", {"argv": ["replacement"]}, "execute", result)[0] == "unrelated"
    assert failure.problem


def test_driver_with_unrelated_literal_output_cannot_use_expectation_repair(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER + "print('unrelated')\n")
    fx.feature.start(**{**PLAN, "protected": [{**BASE, "expected": "not printed"}]})
    key = stage(fx, BASE, {"stdout": "7,8\nunrelated", "exit_code": 0, "ok": True})
    with pytest.raises(HarnessError):
        fx.feature.start(**amend(key, {**BASE, "expected": "unrelated"}))


def amend(receipt, protected, **other):
    return {**PLAN, "protected": [protected], **other,
            "amendment": {"receipt": receipt, "failed_assumption": "The original verification method was invalid."}}


@pytest.mark.parametrize("mode", ["unsupported_keyword", "literal", "docstring"])
def test_actual_driver_repair_requires_new_original_and_candidate(settings, skills, mode):
    settings.execution.max_context_chars = 58000
    (settings.workspace / "drawing.py").write_bytes(ORIGINAL.encode())
    (settings.workspace / "probe.py").write_bytes(PROBE.encode())
    unit = mode == "docstring"
    bad = UNIT if unit else WRONG if mode == "unsupported_keyword" else {**BASE, "expected": NARRATIVE}
    fixed = {**UNIT, "expected": "OK"} if unit else BASE
    if unit:
        (settings.workspace / "test_drawing.py").write_text(TEST.replace(": self.assertEqual",
            f':\n        """{NARRATIVE}"""\n        self.assertEqual'))
    observations = []
    packets = []

    def repair(messages):
        event = json.loads(messages[-1]["content"])
        observations.append(event["result"]["feature_check"])
        return "plan_feature", amend(event["receipt"], fixed)

    state, reply, _ = run_chat(settings, skills, PROMPT, [
        READ, ("plan_feature", {**PLAN, "protected": [bad]}), run(bad), repair,
        run(fixed), write(CANDIDATE, ORIGINAL, "drawing.py"), run(FLIP), run(fixed), "Ready.", verdict(packets)])
    actions = [e["data"] for e in state["events"] if e["type"] == "tool_result"]
    assert state["status"] == "completed", (reply, [a.get("error") for a in actions])
    assert not observations[0]["passed"] and "amendment.receipt=" in observations[0]["guidance"]
    if unit:
        assert NARRATIVE in actions[2]["result"]["stderr"] and "docstring" in observations[0]["guidance"]
        assert NARRATIVE not in packets[0]["observations"][1]["actual"]
        assert packets[0]["observations"][1]["actual"] == "Ran 1 test\nOK"
    assert packets[0]["amendments"][0]["original_protected"] == bad
    assert packets[0]["observations"][1]["baseline"]["receipt"] == actions[4]["receipt"]
    assert packets[0]["observations"][1]["baseline"]["receipt"] != actions[2]["receipt"]
    assert packets[0]["observations"][1]["passed"]


def stage(fx, case, result):
    args = {"argv": case["argv"]}
    key = fx.outcome.observe("run_command", args, {"ok": True, "result": result})
    fx.changes.last_revision = revision(snapshot(fx.files)[0])
    fx.feature.observe(args, result, key)
    return key


@pytest.mark.parametrize("violation", ["label", "input", "echo", "different_error", "incomplete", "stale", "receipt",
                                      "no_recheck", "scenario", "drop", "replay"])
def test_unsupported_keyword_does_not_permit_new_objective_or_substitute(settings, violation):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(PROBE)
    other = fx.root / "second.py"
    other.write_text("from drawing import render\n" + ("print('7,8')\n" if violation == "echo" else "print(render([9, 9]))\n"))
    fx.feature.start(**{**PLAN, "protected": [WRONG]})
    result = FAILURE.copy()
    if violation == "different_error":
        result["stderr"] = "ValueError: cannot parse"
    if violation == "incomplete":
        result["output_truncated"] = True
    key = stage(fx, WRONG, result)
    revised = amend(key, {**BASE})
    if violation == "label":
        revised["protected"][0]["behavior"] = "An unrelated behavior"
    if violation in {"echo", "input"}:
        revised["protected"][0]["argv"] = [sys.executable, "-B", other.name]
    if violation == "scenario":
        revised["scenario"] = {**FLIP, "expected": "different output"}
    if violation == "drop":
        revised.update(impact="isolated", protected=[])
    if violation == "stale":
        (fx.root / "extra.txt").write_text("changed")
    if violation == "receipt":
        fx.invoke(READ)
        revised["amendment"]["receipt"] = list(fx.outcome.receipts)[-1]
    if violation in {"no_recheck", "replay"}:
        fx.feature.start(**revised)
        assert not fx.feature.plan["baseline"] and fx.outcome.receipts[key]["historical"]
        with pytest.raises(HarnessError):
            if violation == "replay":
                fx.feature.start(**amend(key, WRONG))
            else:
                fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))
    else:
        with pytest.raises(HarnessError):
            fx.feature.start(**revised)
    assert (fx.root / "drawing.py").read_bytes() == ORIGINAL.encode()


def test_literal_repair_keeps_original_full_output_and_prior_success_locks_method(settings):
    fx = Fixture(settings)
    (fx.root / "probe.py").write_text(DRIVER)
    bad = {**BASE, "expected": NARRATIVE}
    fx.feature.start(**{**PLAN, "protected": [bad]})
    key = stage(fx, bad, {"stdout": "7,8 total", "exit_code": 0, "ok": True})
    with pytest.raises(HarnessError):
        fx.feature.start(**amend(key, {**BASE, "expected": "nonexistent"}))
    fx.feature.start(**amend(key, BASE))
    assert not fx.feature.plan["baseline"]
    stage(fx, BASE, {"stdout": "7,8 edited", "exit_code": 0, "ok": True})
    assert not fx.feature.plan["baseline"]
    stage(fx, BASE, {"stdout": "7,8 total", "exit_code": 0, "ok": True})
    assert signature(BASE) in fx.feature.plan["baseline"]
    key = stage(fx, BASE, {"stdout": "other result", "exit_code": 0, "ok": True})
    with pytest.raises(HarnessError, match="Keep all protected"):
        fx.feature.start(**amend(key, {**BASE, "expected": "other result"}))


def test_verbose_docstring_before_plan_cannot_seed_a_cached_baseline(settings):
    fx = Fixture(settings)
    (fx.root / "test_drawing.py").write_text(TEST)
    result = {"ok": True, "exit_code": 0, "stderr": f"{NARRATIVE} ... ok\nRan 1 test in 0.01s\n\nOK\n"}
    stage(fx, UNIT, result)
    fx.feature.start(**{**PLAN, "protected": [UNIT]})
    assert not fx.feature.plan["baseline"]
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(CANDIDATE, ORIGINAL, "drawing.py"))


def test_two_fixed_assertion_groups_can_reverify_after_independent_literal_repairs(settings, skills):
    settings.execution.max_steps = 24
    settings.execution.max_context_chars = 58000
    (settings.workspace / "drawing.py").write_bytes(ORIGINAL.encode())
    (settings.workspace / "probe.py").write_text(DRIVER)
    tests = TEST + ("    def test_empty(self): self.assertEqual(render([]), '')\n"
                    "    def test_order(self): self.assertEqual(render([3, 2]), '3,2')\n")
    invalid = tests.replace("render([7, 8])", "render([7, 8], reverse=False)").replace(
        "render([3, 2])", "render([3, 2], reverse=False)")
    argv = UNIT["argv"][:-1]
    cases = [{**UNIT, "argv": [*UNIT["argv"], "test_drawing.Rendering.test_empty"]},
             {**UNIT, "argv": [*argv, "test_drawing.Rendering.test_order"], "behavior": "Keep the order",
              "expected": "the result preserves the order"}]
    corrected = [{**case, "expected": expected} for case, expected in zip(cases, ["Ran 2 tests", "Ran 1 test"])]

    def adjust(index):
        def amendment(messages):
            ref = json.loads(messages[-1]["content"])["receipt"]
            return "plan_feature", {**PLAN, "protected": corrected[:index+1] + cases[index+1:],
                                    "amendment": {"receipt": ref, "failed_assumption": "Use the measured count."}}
        return amendment

    packets = []
    state, reply, _ = run_chat(settings, skills, PROMPT, [
        READ, ("plan_feature", {**PLAN, "protected": cases}),
        ("write_file", {"path": "test_drawing.py", "content": invalid}),
        run(cases[0]), run(cases[1]), write(tests, invalid, "test_drawing.py"),
        run(cases[0]), adjust(0), run(cases[1]), adjust(1), run(cases[0]), run(cases[1]),
        write(CANDIDATE, ORIGINAL, "drawing.py"), run(FLIP), run(cases[0]), run(cases[1]), "Ready.", verdict(packets)])
    results = [e["data"] for e in state["events"] if e["type"] == "tool_result"]
    assert len(results) >= 12 and results[7]["ok"] and results[9]["ok"], [r.get("error") for r in results]
    assert results[10]["ok"] and results[11]["ok"], [r.get("error") for r in results[10:12]]
    checks = [r["result"]["feature_check"] for r in results if r["name"] == "run_command"]
    assert [(c["exit"], c["passed"]) for c in checks] == [(1, False)] * 2 + [(0, False)] * 2 + [(0, True)] * 5
    assert len({c["receipt"] for c in checks}) == 9
    assert state["status"] == "completed" and len(packets[0]["amendments"]) == 2, reply
    assert (settings.workspace / "test_drawing.py").read_text() == tests


def test_unchanged_failed_commands_still_require_new_evidence():
    recovery = TaskRecovery()
    args = {"argv": UNIT["argv"]}
    recovery.record("run_command", args, "execute", {"ok": True, "result": FAILURE})
    for _ in range(2):
        with pytest.raises(HarnessError) as caught:
            recovery.check_retry("run_command", args, "execute")
        assert caught.value.code == "recovery_already_attempted"
