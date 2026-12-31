"""Ordinary feature plans are proposals. Only current receipts can prove the candidate."""
import asyncio
from copy import deepcopy
import json
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.config import ModelConfig
from agent_harness.runtime.coding_evidence import annotate
from agent_harness.runtime.feature_delivery import independent_review, ordinary_body, review_decision
from agent_harness.runtime.manager import StepBudget
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.tests.test_answer_review import judge
from agent_harness.tests.test_coding_preparation import Fixture, create
from agent_harness.tests.test_feature_delivery import prepare, run, verdict, write, FIXED, NEW, PROMPT
from agent_harness.tests.test_runner_values import run as execute
from agent_harness.tests.test_task_recovery import run_chat


OLD = "def minutes(hours):\n    return hours * 60\n"
FIX = "def minutes(hours):\n    return round(hours * 60)\n"
BASIC = """import unittest
from duration import minutes

class Clock(unittest.TestCase):
    def test_whole(self):
        self.assertEqual(minutes(2), 120)
"""
FRACTION = BASIC.replace("test_whole", "test_fraction").replace("minutes(2), 120", "minutes(0.51), 31")
READ = "read_file", {"path": "duration.py"}
REQUEST = "Fix duration.py to round fractional minutes. Preserve whole hours. Run the tests."


def case(label, selector):
    return dict(behavior=label, argv=[sys.executable, "-B", "-m", "unittest", selector],
                expected="OK", source="verdict")


BASE = case("Whole hours", "test_duration.Clock.test_whole")
FUTURE = case("Rounded minutes", "test_duration.Clock.test_fraction")
ACTUAL = case("Rounded minutes", "test_rounding.Clock.test_fraction")
PLAN = dict(owner="duration.py", targets=["duration.py", "test_duration.py", "scale.py"],
            impact="shared", reason="Shared conversion.", scenario=FUTURE, protected=[BASE])


def setup(root):
    for path, body in [("duration.py", OLD), ("test_duration.py", BASIC), ("scale.py", "UNIT = 60\n")]:
        (root / path).write_bytes(body.encode())


def test_unwritten_suggestions_are_not_operator_commitments_even_after_restore(settings):
    fx = Fixture(settings, REQUEST)
    setup(fx.root)
    fx.invoke(READ)
    fx.feature.start(**PLAN)
    restored = TaskOutcome(deepcopy(fx.outcome.checkpoint()))
    assert restored.targets == ["duration.py"]
    assert restored.feature["cases"][1] == BASE
    with pytest.raises(HarnessError, match="existing test"):
        fx.invoke(write(FRACTION, BASIC, "test_duration.py"))
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(FIX, OLD, "duration.py"))


def test_separate_prepared_test_can_replace_a_future_selector_before_delivery(settings, skills):
    setup(settings.workspace)
    packets = []

    def choose(messages):
        receipt = json.loads(messages[-1]["content"])["receipt"]
        return "plan_feature", dict(PLAN, targets=["duration.py"], scenario=ACTUAL,
                                    amendment={"receipt": receipt, "failed_assumption": "Use a separate test file."})

    state, answer, _ = run_chat(settings, skills, REQUEST, [
        READ, ("plan_feature", PLAN), run(BASE), write(FIX, OLD, "duration.py"),
        create("test_rounding.py", FRACTION), choose, run(ACTUAL), run(BASE),
        "Fractional minutes now round to the nearest minute. Whole hours are unchanged.", verdict(packets)])
    assert state["status"] == "completed", (answer, state.get("error"))
    packet, = packets
    assert packet["amendments"][0]["original"] == FUTURE
    assert packet["scope"]["targets"] == ["duration.py"]
    new, old = packet["observations"]
    assert new["argv"] == ACTUAL["argv"] and new["passed"]
    assert old["passed"] and old["baseline"]["receipt"] != old["receipt"]
    assert (settings.workspace / "test_duration.py").read_bytes() == BASIC.encode()
    assert (settings.workspace / "scale.py").read_bytes() == b"UNIT = 60\n"


def test_single_text_version_is_reviewed_and_delivered(settings, skills):
    packets = []
    body = "The new option prints NEW."
    raw = json.dumps({"text": body})

    def use_full_revision(messages):
        current = json.loads(messages[1]["content"])["observations"][0]["revision"]
        return judge(packets, revision=current)(messages)

    state, answer, _ = run_chat(settings, skills, PROMPT, [
        *prepare(settings), write(FIXED), run(NEW), raw, use_full_revision])
    assert state["status"] == "completed", answer
    packet, = packets
    assert packet["proposed_answer"] == raw and packet["ordinary_answer"] == body
    assert len(packet["current_revision"]) == 64 and packet["current_revision"][:16] == packet["revision"]
    assert answer == body + "\n\n" + packet["ordinary_footer"]


def test_requested_json_uses_the_original_even_when_plain_body_exists(settings, skills):
    packets = []
    raw = '{ "text" : "The new option prints NEW." }'
    state, answer, _ = run_chat(settings, skills, PROMPT + " Reply only as JSON with one text field.", [
        *prepare(settings), write(FIXED), run(NEW), raw, judge(packets, presentation="requested_format")])
    assert state["status"] == "completed" and answer == raw
    packet, = packets
    assert packet["ordinary_answer"] == json.loads(raw)["text"]
    assert packet["proposed_answer"] == raw


def test_transport_is_not_a_plain_answer_or_a_way_to_override_a_negative_review():
    yes = dict(revision="r", approved=True, candidate_approved=True, answer_approved=True,
               presentation="ordinary", findings=[])

    def reviewed(text, **changes):
        return review_decision({"content": json.dumps({**yes, **changes})},
                               {"revision": "r", "proposed_answer": text})

    for text in ['{"text":"first","text":"second"}', '{"text":""}', '{"text":42}', '{"text":{"part":"x"}}',
                 json.dumps({"text": json.dumps({"handoff": "internal"})}),
                 json.dumps({"text": json.dumps({"action": "final", "content": "hidden"})}),
                 json.dumps({"text": json.dumps({"text": "nested"})})]:
        assert ordinary_body(text) is None
        assert not reviewed(text)["approved"]
    for text in ['{"text":"fine","other":2}', '{"text":"broken"', '{"result":"x"}', 'Plain']:
        assert ordinary_body(text) is None
    assert not reviewed('{"text":"unsupported"}', answer_approved=False)["approved"]
    assert not reviewed('{"text":"unsupported"}', presentation="internal")["approved"]


def test_redirect_before_changes_keeps_the_baseline_and_candidate_obligations(settings):
    fx = Fixture(settings, REQUEST)
    setup(fx.root)
    fx.invoke(READ)
    fx.feature.start(**PLAN)
    fx.invoke(create("test_rounding.py", FRACTION))
    revised = dict(PLAN, targets=["duration.py"], scenario=ACTUAL)
    for change in [dict(targets=["scale.py"]), dict(protected=[]), dict(scenario=dict(ACTUAL, expected="Done")),
                   dict(scenario=case("Rounded minutes", "test_rounding.Clock.unexecuted")),
                   dict(amendment={"receipt": "not-a-receipt", "failed_assumption": "Unverified"})]:
        saved = deepcopy(fx.outcome.checkpoint())
        with pytest.raises(HarnessError):
            fx.feature.start(**{**revised, **change})
        assert fx.outcome.checkpoint() == saved
    result = fx.feature.start(**revised)
    assert not result["verified"] and result["before_edit"] == [BASE]
    assert result["after_edit"] == [ACTUAL, BASE]
    assert fx.feature.inspect()[2]
    with pytest.raises(HarnessError, match="original behavior"):
        fx.invoke(write(FIX, OLD, "duration.py"))


def test_operator_targets_and_original_bytes_cannot_be_retired(settings):
    fx = Fixture(settings, "Fix duration.py and scale.py. Preserve original hours.")
    setup(fx.root)
    fx.invoke(READ)
    fx.feature.start(**PLAN)
    assert set(fx.outcome.targets) == {"duration.py", "scale.py"}
    fx.invoke(create("test_rounding.py", FRACTION))
    with pytest.raises(HarnessError, match="required"):
        fx.feature.start(**dict(PLAN, targets=["duration.py"], scenario=ACTUAL))
    (fx.root / "scale.py").write_bytes(b"CHANGED = True\n")
    with pytest.raises(HarnessError, match="outside this plan"):
        fx.feature.start(**dict(PLAN, scenario=ACTUAL))


def measure(fx, case, **flags):
    args = {"argv": case["argv"]}

    async def perform():
        return {**execute(fx.root, args["argv"]), **flags}

    result = asyncio.run(fx.changes.observe("run_command", args, perform))
    key = fx.outcome.observe("run_command", args, {"ok": True, "result": result})
    record = fx.outcome.receipts[key]
    annotate(record, fx.changes, "run_command", args, result)
    fx.feature.reconcile("run_command", args, record)
    fx.feature.observe(args, result, key)
    return key, result


DISCOVER = case("Original duration suite", "discover")
EXTENSION = FRACTION.replace("minutes", "rounded")
EXTENDED = OLD + "\ndef rounded(hours):\n    return round(minutes(hours))\n"


def discovery_trial(settings):
    fx = Fixture(settings, REQUEST)
    setup(fx.root)
    fx.invoke(READ)
    fx.feature.start(**dict(PLAN, scenario=ACTUAL, protected=[DISCOVER]))
    first, result = measure(fx, DISCOVER)
    assert result["feature_check"]["passed"]
    fx.invoke(create("test_rounding.py", EXTENSION))
    failed, result = measure(fx, DISCOVER)
    assert result["exit_code"] == 1 and "ImportError" in result["stderr"]
    assert not result["feature_check"]["passed"] and fx.outcome.receipts[failed]["status"] == "failed"
    return fx, first, failed


def test_new_test_can_import_a_future_interface_without_losing_original_discovery(settings):
    fx, first, failed = discovery_trial(settings)
    fx.invoke(write(EXTENDED, OLD, "duration.py"))
    assert measure(fx, ACTUAL)[1]["feature_check"]["passed"]
    assert fx.feature.inspect()[2]
    last, current = measure(fx, DISCOVER)
    assert current["feature_check"]["passed"] and fx.outcome.receipts[last]["test"]["passed"] == 2
    _, observations, gap = fx.feature.inspect()
    assert not gap and observations[1]["baseline"]["receipt"] == first
    assert observations[1]["receipt"] == last and not fx.outcome.receipts[failed]["check"]["passed"]
    assert "Ran 2 tests" in observations[1]["actual"]


def test_later_real_regression_cannot_use_the_earlier_discovery(settings):
    fx, _, _ = discovery_trial(settings)
    broken = EXTENDED.replace("return hours * 60", "return hours * 60 if hours != 2 else 0")
    fx.invoke(write(broken, OLD, "duration.py"))
    assert measure(fx, ACTUAL)[1]["feature_check"]["passed"]
    assert not measure(fx, DISCOVER)[1]["feature_check"]["passed"]
    assert fx.feature.inspect()[2]


def test_real_current_selection_can_be_cited_without_repeating_a_passing_run(settings):
    fx = Fixture(settings, REQUEST)
    setup(fx.root)
    fx.invoke(READ)
    fx.feature.start(**PLAN)
    assert measure(fx, BASE)[1]["feature_check"]["passed"]
    fx.invoke(write(FIX, OLD, "duration.py"))
    fx.invoke(create("test_rounding.py", FRACTION))
    actual, result = measure(fx, ACTUAL)
    assert result["ok"] and "feature_check" not in result
    assert measure(fx, BASE)[1]["feature_check"]["passed"]
    updated = fx.feature.start(**dict(PLAN, targets=["duration.py"], scenario=ACTUAL,
                                    amendment={"receipt": actual, "failed_assumption": "Selected a separate file."}))
    assert not updated["after_edit"] and not fx.feature.inspect()[2]
    assert fx.feature.inspect()[1][0]["receipt"] == actual


def test_latest_failure_on_the_same_selection_cannot_supply_a_reusable_verdict(settings):
    fx = Fixture(settings, REQUEST)
    setup(fx.root)
    fx.invoke(READ)
    fx.feature.start(**PLAN)
    measure(fx, BASE)
    fx.invoke(write(FIX, OLD, "duration.py"))
    fx.invoke(create("test_rounding.py", FRACTION))
    first, result = measure(fx, ACTUAL)
    assert result["ok"]
    latest, _ = measure(fx, ACTUAL, ok=False, exit_code=1, stderr="Interrupted.")
    assert fx.outcome.receipts[first]["historical"]
    attempt = dict(PLAN, scenario=ACTUAL,
                   amendment={"receipt": first, "failed_assumption": "Use the current selection."})
    with pytest.raises(HarnessError, match="fresh observation"):
        fx.feature.start(**attempt)
    attempt["amendment"]["receipt"] = latest
    pending = fx.feature.start(**attempt)
    assert ACTUAL in pending["after_edit"] and fx.feature.inspect()[2]


def test_measured_failure_cannot_be_amended_into_an_unrelated_success(settings):
    fx = Fixture(settings, REQUEST)
    setup(fx.root)
    (fx.root / "test_rounding.py").write_bytes(FRACTION.encode())
    fx.invoke(READ)
    fx.feature.start(**dict(PLAN, scenario=ACTUAL))
    measure(fx, BASE)
    fx.invoke(write(OLD.replace("hours * 60", "int(hours * 60)"), OLD, "duration.py"))
    failure, result = measure(fx, ACTUAL)
    assert result["exit_code"] == 1 and fx.outcome.receipts[failure]["failed_cases"]
    change = dict(PLAN, scenario=case("Rounded minutes", "test_duration.py"),
                  amendment={"receipt": failure, "failed_assumption": "Use the other file."})
    with pytest.raises(HarnessError, match="assertion failure"):
        fx.feature.start(**change)
    assert fx.feature.inspect()[2]


def test_ordinary_chat_can_finish_after_the_expanded_suite_fails_during_preparation(settings, skills):
    setup(settings.workspace)
    packets = []
    plan = dict(PLAN, scenario=ACTUAL, protected=[DISCOVER])
    state, answer, _ = run_chat(settings, skills, REQUEST, [
        READ, ("plan_feature", plan), run(DISCOVER), create("test_rounding.py", EXTENSION), run(DISCOVER),
        write(EXTENDED, OLD, "duration.py"), run(ACTUAL), run(DISCOVER),
        "Rounded conversion is available, with whole-hour behavior preserved.", verdict(packets)])
    commands = [e["data"]["result"] for e in state["events"]
                if e["type"] == "tool_result" and e["data"]["name"] == "run_command"]
    assert [r["exit_code"] for r in commands] == [0, 1, 0, 0]
    assert not commands[1]["feature_check"]["passed"]
    assert state["status"] == "completed", (answer, state.get("error"))
    packet, = packets
    original = packet["observations"][1]
    assert original["baseline"]["receipt"] == commands[0]["feature_check"]["receipt"]
    assert original["receipt"] == commands[-1]["feature_check"]["receipt"]
    assert original["includes_original_selection"] and original["passed"]


STAMP = "c13f98d6" * 8
REVIEW = dict(revision=STAMP[:16], current_revision=STAMP, proposed_answer="The chart is ready.", command_outputs=[],
              operator_instructions=["Finish the chart."], observations=[{"revision": "a" * 64}])
YES = dict(revision=STAMP[:16], approved=True, candidate_approved=True, answer_approved=True,
           presentation="ordinary", findings=[])


def test_only_the_two_exact_current_review_ids_are_accepted():
    def decision(revision, packet=REVIEW):
        return review_decision({"content": json.dumps(dict(YES, revision=revision))}, packet)

    assert decision(STAMP)["approved"] and decision(STAMP[:16])["approved"]
    for wrong in [STAMP[:15], STAMP[:17], STAMP[:32], STAMP[:-1], STAMP + "e",
                  STAMP[:16] + "0" * 48, STAMP.upper(), "a" * 64, None, []]:
        with pytest.raises(ValueError):
            decision(wrong)
    with pytest.raises(ValueError):
        decision(STAMP, dict(REVIEW, revision="b" * 16))
    with pytest.raises(ValueError):
        decision(STAMP, {"revision": STAMP[:16], "observations": [{"revision": STAMP}]})


def review_with_budget(first, second, limit=2):
    budget = StepBudget(limit)
    prompts = []

    class Reviewer:
        def __init__(self, config):
            assert config.max_retries == 0

        async def complete(self, messages, schemas, emit, tools):
            assert not tools and not schemas and json.loads(messages[1]["content"]) == REVIEW
            prompts.append(messages[0]["content"])
            return {"content": json.dumps(first if len(prompts) == 1 else second)}

    result = asyncio.run(independent_review(REVIEW, Reviewer, ModelConfig(provider="fake"), None, budget, 58000))
    assert budget.used == len(prompts)
    return result, prompts


def test_only_the_reviewer_can_supply_missing_fields_once_within_budget():
    incomplete = {k: v for k, v in YES.items() if k != "approved"}
    decision, prompts = review_with_budget(incomplete, dict(YES, revision=STAMP))
    assert decision["approved"] and len(prompts) == 2 and "approved" in prompts[1][len(prompts[0]):]
    for invalid in [incomplete, dict(YES, revision="b" * 64), dict(YES, answer_approved=False),
                    dict(YES, findings=["The axis is incorrect."])]:
        decision, prompts = review_with_budget(incomplete, invalid, 5)
        assert not decision["approved"] and len(prompts) == 2
    decision, prompts = review_with_budget(incomplete, YES, 1)
    assert not decision["approved"] and len(prompts) == 1
    for veto in [dict(incomplete, candidate_approved=False), dict(incomplete, presentation="internal"),
                 dict(incomplete, findings=["Inspect the axis."]), dict(incomplete, revision="0" * 64),
                 dict(incomplete, extra=True), dict(YES, approved=False), dict(YES, answer_approved=False)]:
        decision, prompts = review_with_budget(veto, YES)
        assert not decision["approved"] and len(prompts) == 1


@pytest.mark.parametrize("when,selection", [("before_plan", "discovery"), ("before_edit", "split"),
                                            ("after_edit", "file")])
def test_prepared_assertions_need_current_coverage_in_either_order(settings, when, selection):
    fx = Fixture(settings, REQUEST + " Also retain examples for short intervals in a separate test.")
    setup(fx.root)
    existing = BASIC + FRACTION[FRACTION.index("    def test_fraction"):]
    (fx.root / "test_duration.py").write_bytes(existing.encode())
    (fx.root / "test_units.py").write_bytes(BASIC.replace("minutes(2)", "2 * 60").encode())
    extra = BASIC.replace("test_whole", "test_minute").replace("minutes(2), 120", "minutes(1), 60")
    extra += "    def test_short(self):\n        self.assertEqual(minutes(0.04), 2)\n"
    add = create("test_intervals.py", extra)
    fx.invoke(READ)
    if when == "before_plan":
        fx.invoke(add)
    fx.feature.start(**dict(PLAN, targets=["duration.py"]))
    if when == "before_edit":
        fx.invoke(add)
        assert measure(fx, case("Stale", "test_intervals.Clock.test_minute"))[1]["ok"]
    assert measure(fx, BASE)[1]["feature_check"]["passed"]
    fx.invoke(write(FIX, OLD, "duration.py"))
    if when == "after_edit":
        fx.invoke(add)
    for selected in [FUTURE, BASE, case("Other", "test_units.py")]:
        assert measure(fx, selected)[1]["ok"]
    assert "test_intervals.py" in fx.feature.inspect()[2]
    if selection == "split":
        measure(fx, case("One case", "test_intervals.Clock.test_minute"))
        assert "test_intervals.py" in fx.feature.inspect()[2]
        final = case("Other case", "test_intervals.Clock.test_short")
    else:
        final = DISCOVER if selection == "discovery" else case("Both cases", "test_intervals.py")
    ref, result = measure(fx, final)
    assert result["ok"] and not fx.feature.inspect()[2]
    fx.outcome.receipts[ref]["historical"] = True
    assert "test_intervals.py" in fx.feature.inspect()[2]
