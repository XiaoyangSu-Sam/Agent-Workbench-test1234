"""The implementer delivers a user result. The independent reviewer owns the verdict."""
import asyncio
import json

import pytest

from agent_harness.config import ModelConfig
from agent_harness.runtime.feature_delivery import independent_review
from agent_harness.tests.test_feature_delivery import FIXED, NEW, PROMPT, prepare, run, verdict, write
from agent_harness.tests.test_task_recovery import run_chat


PACKET = {"revision": "a" * 16, "operator_instructions": ["Return the length in metres."],
          "proposed_answer": "The result is 75.", "command_outputs": [{
              "argv": ["measure"], "stdout": "75", "stderr": "", "incomplete": False}]}
INCOMPLETE = {"revision": PACKET["revision"], "presentation": "ordinary", "candidate_approved": False,
              "answer_approved": False, "findings": ["The measurement is still in centimetres."]}


def review(content, **fields):
    prompts, steps = [], []

    class Reviewer:
        def __init__(self, config):
            assert config.max_retries == 0

        async def complete(self, messages, schemas, emit, tools):
            assert not schemas and not tools
            prompts.append(messages[0]["content"])
            assert json.loads(messages[1]["content"]) == PACKET
            return {"content": content, **fields}

    config = ModelConfig(provider="fake")
    result = asyncio.run(independent_review(PACKET, Reviewer, config, None, lambda: steps.append(1), 58000))
    assert len(prompts) == len(steps) == 1
    return result, prompts[0]


def test_review_has_an_independent_expectation_and_complete_contract():
    response, prompt = review(json.dumps({**INCOMPLETE, "approved": False}))
    assert not response["approved"] and "centimetres" in response["finding"]
    assert "derive" in prompt.lower() and "invariants" in prompt.lower()
    required = prompt.split("Required fields", 1)[1].split("Optional", 1)[0]
    assert all(key in required for key in ["revision", "candidate_approved", "answer_approved",
                                          "presentation", "findings", "approved"])
    assert "approved" in required.replace("candidate_approved", "").replace("answer_approved", "")


def test_missing_overall_decision_retains_a_bounded_diagnostic_only():
    problem = "Check the unit conversion. token=private-example Bearer temporary-value " + "x" * 1800
    result, _ = review(json.dumps({**INCOMPLETE, "findings": [problem]}))
    assert result["approved"] is False and "Check the unit conversion" in result["finding"]
    assert "reviewer" in result["finding"] and "user-facing" in result["finding"]
    assert len(result["finding"]) <= 800
    assert "private-example" not in result["finding"] and "temporary-value" not in result["finding"]


@pytest.mark.parametrize("change", [{"revision": "stale"}, {"findings": "centimetres"}, {"extra": 1},
                                     {"answer_approved": 0}, {"presentation": None},
                                     {"candidate_approved": True, "answer_approved": True, "findings": []}])
def test_incomplete_unsafe_or_stale_reviews_cannot_contribute_a_decision(change):
    result, _ = review(json.dumps({**INCOMPLETE, **change}))
    assert result["approved"] is False and "centimetres" not in result["finding"]
    assert "reviewer" in result["finding"] and "user-facing" in result["finding"]


def test_untrusted_review_structure_has_no_fallback_authority():
    for content, fields in [
            ('{"revision":"stale",' + json.dumps(INCOMPLETE)[1:], {}),
            (json.dumps(INCOMPLETE), {"tool_calls": [{"id": "x"}]}),
            ("centimetres", {}),
            (json.dumps({**INCOMPLETE, "candidate_approved": True, "answer_approved": True,
                         "findings": [], "explanation": "centimetres"}), {})]:
        result, _ = review(content, **fields)
        assert result["approved"] is False and "centimetres" not in result["finding"]


def test_missing_review_field_leaves_a_user_answer_correction_route(settings, skills):
    packets = []
    corrected = "The requested option prints NEW."

    def incomplete(messages):
        packet = json.loads(messages[1]["content"])
        packets.append(packet)
        return json.dumps({**INCOMPLETE, "revision": packet["revision"], "candidate_approved": True,
                           "findings": ["Include the actual console output."]})

    state, reply, calls = run_chat(settings, skills, PROMPT + " Include the output.", [
        *prepare(settings), write(FIXED), run(NEW), "Implemented.", incomplete, corrected, verdict(packets)])
    assert state["status"] == "completed" and reply.startswith(corrected), reply
    assert len(calls) == 8 and len(packets) == 2
    assert packets[0]["revision"] == packets[1]["revision"]
    assert "Include the actual console output." in calls[6] and "user-facing" in calls[6]
    assert sum(e["type"] == "tool_result" and e["data"]["name"] == "run_command" for e in state["events"]) == 1
