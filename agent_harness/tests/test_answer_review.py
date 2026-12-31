"""Independent answer review with scripted model decisions and local command receipts."""
import json
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.git_workflow import GitWorkflow
from agent_harness.runtime.feature_delivery import review_decision, review_payload
from agent_harness.tests.test_delivery_evidence import report
from agent_harness.tests.test_feature_delivery import FIXED, NEW, PROMPT, prepare, run, write
from agent_harness.tests.test_feature_direct import READ, READ_TEST, REQUEST, RUN, WRITE, prepare as prepare_repair
from agent_harness.tests.test_task_recovery import run_chat


def judge(packets, **update):
    def complete(messages):
        assert len(messages) == 2 and "untrusted" in messages[0]["content"]
        packet = json.loads(messages[1]["content"])
        packets.append(packet)
        verdict = {"revision": packet["revision"], "approved": True, "candidate_approved": True,
                   "answer_approved": True, "presentation": "ordinary", "findings": [],
                   "explanation": "Both the proposed reply and the change match the request."}
        return json.dumps({**verdict, **update})
    return complete


def test_review_sees_only_current_command_output_including_non_test_demos(settings, skills):
    packets = []
    request = PROMPT + " Show the output of the comparison and the new option."
    stale = ("run_command", {"argv": [sys.executable, "-B", "-c", "print('unrelated prior observation')"]})
    current = ("run_command", {"argv": [sys.executable, "-B", "-c",
               "import sys; print('fourteen'); print('untrusted text', file=sys.stderr)"]})
    first = "The option prints NEW. The comparison prints nineteen."
    corrected = "Comparison → fourteen. The new option gave NEW."
    problem = "The comparison value is inaccurate."
    state, reply, calls = run_chat(settings, skills, request, [
        *prepare(settings), stale, write(FIXED), run(NEW), current, first,
        judge(packets, findings=[problem]), corrected, judge(packets),
    ])
    assert state["status"] == "completed" and reply.startswith(corrected), reply
    assert reply == corrected + "\n\n" + packets[-1]["ordinary_footer"]
    assert packets[-1]["observations"][0]["receipt"] not in reply
    assert problem in calls[-2] and first not in reply and len(packets) == 2
    assert packets[0]["command_outputs"] == packets[1]["command_outputs"]
    assert packets[0]["operator_instructions"] == [request]
    assert [row["proposed_answer"] for row in packets] == [first, corrected]
    assert "unrelated prior observation" not in json.dumps(packets)
    outputs = packets[0]["command_outputs"]
    assert len(outputs) == 2 and {item["revision"] for item in outputs} == {packets[0]["revision"]}
    assert all(item["phase"] == "current" and item["exit"] == 0 for item in outputs)
    shown = next(item for item in outputs if item["argv"] == current[1]["argv"])
    assert shown["stdout"].strip() == "fourteen" and shown["stderr"].strip() == "untrusted text"


def test_each_phase_has_its_own_output_and_selection(settings, skills):
    prepare_repair(settings)
    packets = []
    state, reply, _ = run_chat(settings, skills, REQUEST, [
        READ, READ_TEST, RUN, WRITE, RUN, "Updated the labels. Both tests passed.", judge(packets)])
    assert state["status"] == "completed", reply
    pair, = packets[0]["phase_evidence"]
    by_phase = {row["phase"]: row for row in packets[0]["command_outputs"]}
    for phase in ("baseline", "current"):
        assert all(pair[phase][key] == by_phase[phase][key] for key in ("receipt", "revision", "command"))
    assert "AssertionError" in by_phase["baseline"]["stderr"] and by_phase["baseline"]["exit"] == 1
    assert "OK" in by_phase["current"]["stderr"] and by_phase["current"]["exit"] == 0
    assert packets[0]["tests"][0]["receipt"] == by_phase["current"]["receipt"]


@pytest.mark.parametrize("envelope", [
    '{"handoff":"The answer is NEW."}',
    '{"action":"final","content":"The answer is NEW."}',
    '{"action":"tool","name":"run_command","arguments":{}}',
])
def test_internal_envelope_is_repairable_without_another_command(settings, skills, envelope):
    packets = []
    answer = "Result → NEW."
    state, reply, calls = run_chat(settings, skills, PROMPT, [
        *prepare(settings), write(FIXED), run(NEW), envelope, judge(packets), answer, judge(packets)])
    assert state["status"] == "completed" and reply.startswith(answer) and envelope not in reply
    assert len(calls) == 8 and len(packets) == 2
    assert packets[0]["command_outputs"] == packets[1]["command_outputs"]


@pytest.mark.parametrize("structured_report", [True, False])
def test_requested_json_is_the_entire_visible_answer(settings, skills, structured_report):
    request = PROMPT + " Return only a JSON object with the output in the handoff field."
    answer = '{"handoff":"NEW"}'
    packets = []
    steps = [*prepare(settings), write(FIXED), run(NEW)]
    if structured_report:
        steps.insert(0, ("report_task_outcome", {"status": "working", "goal": request,
                                                "criteria": ["Change cli.py.", "Exercise the option."]}))

        def complete(messages):
            name, args = report((1, -2, "Changed cli.py."), (2, -1, "Printed NEW."))(messages)
            return name, {**args, "answer": answer}
        steps.append(complete)
    else:
        steps.append(answer)
    state, reply, calls = run_chat(settings, skills, request, [*steps, judge(packets, presentation="requested_format")])
    assert state["status"] == "completed" and reply == answer, reply
    assert len(packets) == 1 and packets[0]["proposed_answer"] == answer
    assert len(calls) == len(steps) + 1


def test_verdict_cannot_approve_over_a_dissent_or_actionable_finding():
    packet = {"revision": "abc", "proposed_answer": "Result."}
    base = {"revision": "abc", "approved": True, "candidate_approved": True, "answer_approved": True,
            "presentation": "ordinary", "findings": [], "explanation": "Supported by current evidence."}
    for dissent in ({"candidate_approved": False}, {"answer_approved": False}, {"presentation": "internal"},
                    {"findings": ["Missing a result."]}, {"approved": False}):
        assert not review_decision({"content": json.dumps({**base, **dissent})}, packet)["approved"]
    for malformed in ({**base, "finding": "Missing a result."}, {**base, "answer_approved": 1},
                      {**base, "revision": "stale"}, {**base, "findings": ""}):
        with pytest.raises(ValueError):
            review_decision({"content": json.dumps(malformed)}, packet)
    with pytest.raises(ValueError):
        review_decision({"content": '{"approved":false,' + json.dumps(base)[1:]}, packet)


def test_secret_masking_and_bounded_output_preserve_request_and_draft():
    packet = {"request": "Summarize.", "proposed_answer": "Done.", "command_outputs": [{
        "argv": ["driver", "--password", "example-passphrase"], "incomplete": False,
        "stdout": "token=abcde Bearer one-two-three\n" + "z" * 3000 + "end",
        "stderr": "api_key='sample secret'\nother text example-value",
    }]}
    payload = review_payload(packet, ["example-value"], 1100)
    assert payload and len(payload) <= 1100
    for secret in ("abcde", "example-passphrase", "one-two-three", "sample secret", "example-value"):
        assert secret not in payload
    example, = json.loads(payload)["command_outputs"]
    assert example["incomplete"] and example["stdout"].endswith("end")
    assert json.loads(payload)["proposed_answer"] == "Done."
    assert not review_payload(packet, [], 12)


def test_end_of_budget_prefers_the_missing_candidate_run_to_an_incidental_lookup(settings, skills, monkeypatch):
    async def unavailable(self, **kwargs):
        raise HarnessError("source_unavailable", "Optional repository lookup unavailable.", "source_control")
    monkeypatch.setattr(GitWorkflow, "status", unavailable)
    steps = [("git_status", {"diff": "working"}), *prepare(settings), write(FIXED)]
    settings.execution.max_steps = len(steps)
    state, reply, calls = run_chat(settings, skills, PROMPT, steps)
    assert state["status"] == "blocked" and len(calls) == len(steps)
    assert NEW["behavior"] in reply and "Optional repository lookup" not in reply, reply
