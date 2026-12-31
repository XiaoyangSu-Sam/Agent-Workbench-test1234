"""Real local unittest receipts. A measured selection is a fact, never a plan amendment."""
from copy import deepcopy
import json

from agent_harness.runtime.feature_delivery import summary_only
from agent_harness.tests.test_coding_preparation import Fixture, create
from agent_harness.tests.test_feature_delivery import run, verdict, write
from agent_harness.tests.test_feature_routes import case, measure
from agent_harness.tests.test_task_recovery import run_chat


REQUEST = "Fix hall.py to reject overbooking. Preserve valid counts and test both cases."
OLD = "def free(total, used):\n    return abs(total - used)\n"
FIX = """def free(total, used):
    if used > total:
        raise ValueError("full")
    return total - used
"""
ORIGINAL = """import unittest
from hall import free

class Room(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(free(6, 0), 6)
"""
NEW = ORIGINAL.replace("test_empty", "test_partial").replace("6, 0), 6", "6, 2), 4") + """
    def test_overflow(self):
        with self.assertRaises(ValueError):
            free(3, 5)
"""
BASE = case("Empty room", "test_hall.Room.test_empty")
PRINTING = NEW.replace("self.assertEqual(free(6, 2), 4)",
                       "actual = free(6, 2)\n        self.assertEqual(actual, 4)\n        print(actual)")
FUTURE = case("Partial booking", "test_hall.Room.test_partial")
NORMAL = case("Partial booking", "test_booking.Room.test_partial")
ERROR = case("Reject overflow", "test_booking.Room.test_overflow")
DISCOVER = case("Room suite", "discover")
DISCOVER["argv"].append("-v")


def prepare(root, scenario):
    (root / "hall.py").write_bytes(OLD.encode())
    (root / "test_hall.py").write_bytes(ORIGINAL.encode())
    return dict(owner="hall.py", targets=["hall.py"], scenario=scenario, protected=[BASE],
                reason="The count and the capacity check share an entry point.")


def candidate(settings, scenario, request=REQUEST, body=NEW):
    fx = Fixture(settings, request)
    plan = prepare(fx.root, scenario)
    fx.invoke(("read_file", {"path": "hall.py"}))
    fx.feature.start(**plan)
    fx.invoke(create("test_booking.py", body))
    assert measure(fx, BASE)[1]["feature_check"]["passed"]
    fx.invoke(write(FIX, OLD, "hall.py"))
    assert measure(fx, BASE)[1]["feature_check"]["passed"]
    return fx, plan


def test_partial_selection_leaves_exception_assertion_pending(settings):
    fx, _ = candidate(settings, NORMAL)
    assert measure(fx, NORMAL)[1]["feature_check"]["passed"]
    assert "test_booking.py" in fx.feature.inspect()[2]
    ref, result = measure(fx, ERROR)
    assert result["ok"] and not fx.feature.inspect()[2]
    fx.outcome.receipts[ref]["historical"] = True
    assert "test_booking.py" in fx.feature.inspect()[2]


def test_measured_methods_are_guidance_only_until_explicit_amendment(settings, monkeypatch):
    fx, plan = candidate(settings, FUTURE, body=PRINTING)
    ref, result = measure(fx, DISCOVER)
    assert result["ok"] and "test_overflow" in result["stderr"] and result["stdout"].strip() == "4"
    assert not fx.outcome.receipts[ref].get("summary_only")
    before = deepcopy(fx.outcome.checkpoint())
    _, checks, gap = fx.feature.inspect()
    assert gap and not checks and ref in gap and "Room.test_partial" in gap and "test_booking.py" in gap
    assert "Room.test_overflow" in gap and "amendment.receipt" in gap and fx.outcome.checkpoint() == before
    row = fx.outcome.receipts[ref]
    for target, key, value in [
        (row, "historical", True), (row, "status", "failed"), (row, "verified_command", ""),
        (row["test"], "revision", fx.feature.setup["revision"]), (row["test"], "optimized", True),
        (row["test"], "outcomes", {"skipped": 1}), (row["test_command"], "selection", []),
        (fx.outcome.receipts, "later", {"failed_tests": ["test_booking.py::Room::test_overflow"],
                                        "failed_revision": row["test"]["revision"], "status": "failed"}),
    ]:
        with monkeypatch.context() as change:
            change.setitem(target, key, value)
            _, checks, gap = fx.feature.inspect()
            assert not checks and gap and ref not in gap and "test_booking.py" not in gap
    chosen = dict(FUTURE, argv=DISCOVER["argv"])
    updated = fx.feature.start(**dict(plan, scenario=chosen, amendment={
        "receipt": ref, "failed_assumption": "The separate test is in the measured collection."}))
    assert not updated["after_edit"]
    _, checks, gap = fx.feature.inspect()
    assert not gap and checks[0]["receipt"] == ref and checks[0]["argv"] == DISCOVER["argv"]


def test_named_method_still_needs_a_decision_and_no_implicit_replacement(settings):
    fx, _ = candidate(settings, FUTURE, REQUEST + " Run Room.test_partial separately.")
    claimed = "test_partial (test_booking.Room.test_partial) ... ok\n"
    fake, _ = measure(fx, case("No method report", "discover"), stdout=claimed)
    assert fake not in fx.feature.inspect()[2]
    ref, result = measure(fx, DISCOVER)
    assert result["ok"]
    before = deepcopy(fx.outcome.checkpoint())
    _, checks, gap = fx.feature.inspect()
    assert not checks and ref in gap and "required commands" in gap and fx.outcome.checkpoint() == before
    _, failed = measure(fx, FUTURE)
    assert failed["exit_code"] != 0 and "Failed example" in fx.feature.inspect()[2]


def test_verbose_summary_tolerates_only_the_runner_separator():
    lines = "test_empty (test_hall.Room.test_empty) ... ok\n"
    summary = "------\nRan 1 test in 0.01s\n\nOK\n"
    for separator in ("", "\n"):
        result = {"stderr": (lines + separator + summary).replace("\n", "\r\n")}
        assert summary_only(result)
        assert not summary_only(dict(result, stdout="ordinary output"))
    assert not summary_only({"stderr": lines + "regular data\n" + summary})


def test_ordinary_turn_gets_measured_hint_and_can_reuse_the_run(settings, skills):
    plan = prepare(settings.workspace, FUTURE)
    packets, references = [], []

    def decide(messages):
        ref = next(json.loads(m["content"])["receipt"] for m in reversed(messages) if m["role"] == "tool")
        hint = messages[0]["content"]
        assert ref in hint and "Room.test_partial" in hint and "amendment.receipt" in hint
        references.append(ref)
        return "plan_feature", dict(plan, scenario=dict(FUTURE, argv=DISCOVER["argv"]),
                                    amendment={"receipt": ref, "failed_assumption": "The test is in a new file."})

    reply = "Overbooking now raises ValueError. A partially booked room still returns the free seats."
    state, answer, _ = run_chat(settings, skills, REQUEST, [
        ("read_file", {"path": "hall.py"}), ("plan_feature", plan), create("test_booking.py", PRINTING),
        run(BASE), write(FIX, OLD, "hall.py"), run(BASE), run(DISCOVER), reply, decide, reply, verdict(packets)])
    outputs = [e["data"]["result"] for e in state["events"]
               if e["type"] == "tool_result" and e["data"]["name"] == "run_command"]
    assert outputs[-1]["stdout"].strip() == "4" and "test_partial" in outputs[-1]["stderr"]
    assert state["status"] == "completed", (answer, state.get("error"))
    packet, = packets
    assert packet["observations"][0]["receipt"] == references[0]
    assert packet["amendments"][0]["original"] == FUTURE
    calls = [e["data"]["name"] for e in state["events"] if e["type"] == "tool_result"]
    assert calls.count("run_command") == 3 and calls.count("plan_feature") == 2
