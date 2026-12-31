"""Scripted turns, real local operations and bounded receipt summaries."""

import json

from agent_harness.runtime.coding_evidence import selection_preview
from agent_harness.runtime.task_outcome import TaskOutcome
from agent_harness.tests.test_coding_preparation import Fixture
from agent_harness.tests.test_delivery_evidence import CHECKS, REQUEST, SUITE, measure
from agent_harness.tests.test_feature_delivery import EXISTING, FIXED, NEW, PROMPT, prepare, run, verdict, write
from agent_harness.tests.test_task_recovery import run_chat


def test_protection_rejections_stay_in_history_but_retire_after_repair(settings, skills):
    read, plan = prepare(settings, [EXISTING])
    rejected = ("plan_feature", dict(plan[1], protected=[], impact="isolated"))
    steps = [read, rejected, read, plan, write(FIXED), run(EXISTING), write(FIXED),
             run(NEW), run(EXISTING), "The new option prints NEW.", verdict([])]
    state, answer, calls = run_chat(settings, skills, PROMPT + " Preserve the old option.", steps)
    assert state["status"] == "completed", answer
    errors = [e["data"]["error"] for e in state["events"] if e["type"] == "tool_result"
              and e["data"].get("error", {}).get("code") == "feature_plan_invalid"]
    plan_error, write_error = [error["message"] for error in errors]
    assert all("plan_feature · " + plan_error in calls[i] for i in (2, 3))
    assert "write_file · " + write_error in calls[5]
    assert "original pending before edits" in calls[4]
    assert "original pending before edits" not in calls[7]
    assert all("The previous reply did not settle" not in call for call in calls)
    assert all("plan_feature · " + plan_error not in call for call in calls[4:])
    assert all("write_file · " + write_error not in call for call in calls[7:])


def test_unresolved_plan_error_reaches_budget_stop(settings, skills):
    settings.execution.max_steps = 2
    state, answer, _ = run_chat(settings, skills, PROMPT + " Preserve the old option.", prepare(settings))
    error, = [e["data"]["error"] for e in state["events"] if e["type"] == "tool_result" and not e["data"]["ok"]]
    assert error["code"] == "feature_plan_invalid" and error["message"] in answer
    assert state["status"] == "blocked"


def test_plan_rejection_and_successful_read_keep_independent_feedback(settings, skills):
    read, plan = prepare(settings)
    missing = "State what the new option prints."
    packets = []
    state, answer, calls = run_chat(settings, skills, PROMPT + " Include the exact output.", [
        read, plan, write(FIXED), run(NEW), "Ready.", verdict(packets, False, missing),
        plan, read, "Ready.",
    ])
    assert any(e["type"] == "tool_result" and e["data"].get("error", {}).get("code") == "feature_plan_invalid"
               for e in state["events"])
    assert all(missing in call and "Previous draft for correction" in call for call in calls[6:])
    assert state["status"] == "blocked" and missing in answer and len(packets) == 1


def test_selection_preview_is_separate_from_pass_count_and_raw_receipt(settings):
    fx = Fixture(settings, REQUEST)
    (fx.root / "test_meter.py").write_text(CHECKS + """
    def test_lowercase(self):
        self.assertTrue("sky".islower())
""")
    suite = measure(fx, ("run_command", {"argv": [*SUITE[1]["argv"][:-1], "discover"]}))
    file = measure(fx, SUITE)
    raw = fx.outcome.receipts[suite]["test"]
    original = json.dumps(raw)
    index = fx.coding.evidence_index()
    full, focused = (index["checks"][key] for key in (suite, file))
    assert full["passed"] == focused["passed"] == 4
    assert full["scope"] == "full" and full["selected"] == raw["paths"][:3]
    assert full["selection_total"] == 4 and full["selection_truncated"]
    assert focused["scope"] == "focused" and focused["selected"] == ["test_meter.py"]
    assert not focused.get("selection_truncated")
    assert '"selection_total": 4' in fx.outcome.guidance(REQUEST, index)
    assert len(raw["paths"]) == 4 and json.dumps(raw) == original


def test_selection_preview_marks_clipped_names_even_when_all_entries_fit():
    exact = ["a.py", "b.py", "c" * 120]
    assert selection_preview(exact) == {"selected": exact}
    long_path = "nested/" * 20 + "check.py"
    shown = selection_preview([long_path], "selection")
    assert shown == {"selection": [long_path[:120]], "selection_total": 1, "selection_truncated": True}


def test_only_shortened_lists_are_labelled_once_in_plain_text():
    task = TaskOutcome()
    task.report("working", goal=REQUEST, criteria=["Run the tests."])
    check = dict(runner="unittest", scope="focused", passed=7)
    names = ["a.py", "b.py", "c.py", "d.py"]
    index = {"revision": "now", "files": {}, "checks": {
        "one": {**check, **selection_preview(names)}, "two": {**check, **selection_preview(names[:1])}}}
    blocker = task.verified_checks(index)
    assert blocker.count("truncated") == 1 and "(4 selected, truncated) · 7 passed" in blocker
    assert "focused a.py · 7 passed" in blocker
    for paths in (names, ["a" * 100, "b" * 100]):
        index["phase_pairs"] = [dict(runner="unittest", scope="focused", **selection_preview(paths, "selection"),
            baseline=dict(receipt="old", revision="before", passed=6, total=7, failed=["case"]),
            current=dict(receipt="one", revision="now", passed=7))]
        line = next(row for row in task.guidance(REQUEST, index).splitlines() if "· baseline old" in row)
        preview = line.split("focused ")[1].split(" · baseline")[0]
        assert preview.count("truncated") == 1 and f"({len(paths)} selected, truncated)" in preview
        assert len(json.dumps(preview)) - 2 <= 150
