"""Plan corrections must not manufacture evidence or bypass tool authorization."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agent_harness.config import ExecutionConfig, ModelConfig
from agent_harness.errors import HarnessError
from agent_harness.runtime.change_receipts import TurnChanges
from agent_harness.runtime.context import compact_schemas
from agent_harness.runtime.feature_delivery import PROPERTIES, matched_source
from agent_harness.runtime.progress import Progress
from agent_harness.runtime.skills import SkillRegistry
from agent_harness.runtime.tools import ToolRegistry
from agent_harness.runtime.turn import run_turn
from agent_harness.store import Store


def test_compact_plan_describes_inputs_without_expanding_the_schema_budget():
    schema = dict(type="object", properties=PROPERTIES, required=["owner", "targets", "scenario"],
                  additionalProperties=False)
    plan = {"type": "function", "function": {"name": "plan_feature", "parameters": schema}}
    other = {"type": "function", "function": {"name": "other", "parameters": schema}}
    compact, ordinary = compact_schemas([plan, other])
    fields = compact["function"]["parameters"]["properties"]
    assert "read_file" in fields["owner"]["description"] and "path" in fields["owner"]["description"]
    assert "distinct product values" in fields["protected"]["description"]
    assert "verdict" in fields["protected"]["description"]
    for check in (fields["scenario"], fields["protected"]["items"]):
        props = check["properties"]
        assert "entry point" in props["argv"]["description"] and "inline" in props["argv"]["description"]
        assert "asserted and printed" in props["expected"]["description"]
        assert props["source"]["enum"] == ["verdict", "value"]
    assert "description" not in ordinary["function"]["parameters"]["properties"]["owner"]
    assert len(json.dumps([compact])) <= 2107  # Previous compact definition, including the tool wrapper.
    assert len(json.dumps(json.dumps([compact]))) <= 2339


def proposals():
    test = ["python", "-m", "pytest", "test_labels.py::test_long"]
    old = dict(behavior="long label", argv=test, source="verdict", expected="1 passed")
    new = dict(old, behavior="short label")
    first = dict(owner="labels.py", targets=["labels.py"], scenario=new)
    duplicate = dict(first, protected=[old], reason="Keep long labels.")
    shared = dict(duplicate, scenario=dict(new, expected="2 passed"))
    inline = dict(duplicate, scenario=dict(new, argv=["python", "-c", "print(12)"]))
    direct = dict(duplicate, scenario=dict(new, argv=["python", "labels.py"]))
    independent = dict(duplicate, scenario=dict(new, argv=[*test[:-1], "test_labels.py::test_short"]))
    return first, duplicate, shared, inline, direct, independent


def exercise(tmp_path, plans, *, follow_up=(), limit=None):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    owner = workspace / "labels.py"
    owner.write_text("def label(): return 'thursday'\n", encoding="utf-8")
    calls = [("read_file", {"path": owner.name}), *(("plan_feature", plan) for plan in plans), *follow_up]
    execution = ExecutionConfig(max_steps=limit or len(calls), approval_mode="execution")
    settings = SimpleNamespace(workspace=workspace, state_dir=tmp_path / "state", root=tmp_path, execution=execution)
    skills = SkillRegistry(tmp_path / "skills")
    tools = ToolRegistry(settings, skills)
    tools.changes = TurnChanges(tools.files, lambda report: None)
    tools.entries["run_command"]["fn"] = lambda **kwargs: pytest.fail("Unauthorized execution")
    store = Store(settings.state_dir / "session.db")
    session = store.create_session()["id"]
    run = store.create_run(session, "local")
    prompt = "Add abbreviated labels to labels.py and preserve the original long labels."
    messages = [{"role": "user", "content": prompt}]
    results, seen, reviews = [], [], []

    async def complete(history, offered, emit, **kwargs):
        index = len(seen)
        name, args = calls[index]
        seen.append(json.loads(history[-1]["content"]) if index else {})
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": str(index), "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}

    async def emit(event, row):
        if event == "tool_result":
            results.append(row)

    async def deny(call, name, args, **kwargs):
        reviews.append(name)
        return False

    with pytest.raises(HarnessError) as error:
        asyncio.run(run_turn(run, session, messages, ModelConfig(provider="fake"), tools, skills,
                             execution, store, emit, deny, model_factory=lambda cfg: SimpleNamespace(complete=complete)))
    assert owner.read_text(encoding="utf-8") == "def label(): return 'thursday'\n"
    return results[1:], seen[2:], reviews, error.value


def test_corrected_constraints_reach_model_and_keep_baselines_and_approval(tmp_path):
    plans = proposals()
    original = plans[-1]["protected"][0]
    follow_up = [("write_file", {"path": "labels.py", "content": "def label(): return 'thu'\n"}),
                 ("run_command", {"argv": original["argv"]})]
    rows, seen, reviews, error = exercise(tmp_path, plans, follow_up=follow_up)
    assert [r["error"]["plan_check"] for r in seen[:5]] == [
        "scope", "distinct_results", "shared_output", "entry_point", "verdict"]
    assert seen[3]["error"]["fields"] == ["scenario.argv"]
    assert "scenario.source" in seen[4]["error"]["fields"]
    assert rows[5]["result"]["before_edit"] == [original]
    assert rows[5]["result"]["after_edit"] == [plans[-1]["scenario"], original]
    assert rows[6]["error"]["code"] == "feature_plan_invalid"
    assert reviews == ["run_command"] and error.code == "approval_denied"


@pytest.mark.parametrize("mode", ["same", "reason", "cycling"])
def test_no_budget_for_repetition_or_cycles(tmp_path, mode):
    _, duplicate, shared, _, _, valid = proposals()
    if mode == "cycling":
        plans = [duplicate, shared, duplicate, shared]
    elif mode == "reason":
        plans = [dict(duplicate, reason=str(i)) for i in range(3)]
    else:
        plans = [duplicate] * 3
    rows, _, reviews, error = exercise(tmp_path, [*plans, valid])
    assert len(rows) == len(plans) and all(r["error"]["code"] == "feature_plan_invalid" for r in rows)
    assert not reviews and error.code == "task_blocked" and "No new evidence" in error.message


def test_ordinary_step_limit_still_applies(tmp_path):
    rows, _, reviews, error = exercise(tmp_path, proposals(), limit=4)
    assert len(rows) == 3 and not reviews and error.code == "task_blocked"


def test_shared_values_and_separate_verdicts_remain_distinct(tmp_path):
    argv = ["python", "labels.py"]
    new = dict(behavior="short", argv=argv, source="value", expected="thu")
    old = dict(new, behavior="long", expected="thursday")
    plan = dict(proposals()[-1], scenario=new, protected=[old])
    rows, _, _, error = exercise(tmp_path, [plan])
    assert rows[0]["result"]["before_edit"] == [old] and error.code == "task_blocked"
    assert matched_source(new, None, ["thursday\n"], [], shared=True) == ""
    assert matched_source(new, None, ["thursday\nthu\n"], [], shared=True) == "value"
    case = proposals()[-1]["scenario"]
    assert matched_source(case, "pytest", ["1 passed"], []) == "verdict"
    assert matched_source(case, "pytest", ["1 passed"], [], shared=True) == ""


def test_plan_repair_neither_clears_staleness_nor_creates_observations():
    progress = Progress("Labels", [])
    read = {"ok": True, "result": {"path": "labels.py", "sha256": "0123"}}
    progress.observe("read_file", {}, read)
    progress.observe("read_file", {}, read)
    prior = progress.last, progress.seen.copy()

    def rejected(args, check, text):
        return progress.observe("plan_feature", args, {"ok": False, "error": {
            "code": "feature_plan_invalid", "stage": "feature", "plan_check": check, "message": text}})

    _, duplicate, shared, inline, direct, _ = proposals()
    assert not rejected(duplicate, "distinct_results", "A")
    assert rejected(shared, "shared_output", "A")
    assert not rejected(shared, "shared_output", "B")
    assert not rejected(dict(inline, protected=[]), "entry_point", "C")
    assert not rejected(dict(inline, owner="other.py"), "entry_point", "C")
    assert rejected(inline, "entry_point", "C")
    assert rejected(direct, "verdict", "C")
    assert progress.stale == 5 and (progress.last, progress.seen) == prior
    progress.observe("plan_feature", {}, {"ok": True, "result": {}})
    for _ in range(3):
        assert not rejected(inline, "entry_point", "C")
    assert progress.exhausted()
