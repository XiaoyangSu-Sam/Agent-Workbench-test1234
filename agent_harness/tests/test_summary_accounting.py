"""Exercise the actual context budget and checkpoint with a scripted summarizer."""
import asyncio
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.errors import HarnessError
from agent_harness.runtime.compaction import WorkingContext
from agent_harness.runtime.model import ModelClient
from agent_harness.store import Store


class Summarizer:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = 0

    async def summarize(self, messages, tokens):
        self.calls += 1
        usage = {"prompt_tokens": 43, "completion_tokens": 6, "total_tokens": 49, "note": "private"}
        if self.outcome == "failed":
            raise HarnessError("request_rejected", "private diagnostic", usage=usage)
        text = json.dumps({"handoff": "Preserve the ledger."}) if self.outcome == "succeeded" else "private"
        return {"content": text, "_usage": usage}


def contexts(settings, client):
    store = Store(settings.state_dir / "summary.sqlite3")
    sid = store.create_session()["id"]
    settings.execution.max_context_chars = 6000
    config = ModelConfig(endpoint="http://fixture", tool_mode="native")

    def reopen(messages):
        return WorkingContext(store, sid, messages, config, settings.execution, client, settings.root)

    return reopen


def test_skip_unproductive_handoff_across_prepares_until_history_grows(settings):
    client = Summarizer("succeeded")
    reopen = contexts(settings, client)
    messages = [{"role": "user", "content": "Preserve the ledger."},
                {"role": "assistant", "content": "a" * 1300},
                {"role": "user", "content": "q" * 950}]
    events = []

    async def emit(kind, data):
        events.append(kind)

    async def scenario():
        instruction = "i" * 3000
        context = reopen(messages)
        for current in (context, context, reopen(messages)):
            # The extra guidance alone would cost more than the archived exchange.
            current.handoff_guidance = "g" * 1400
            view = await current.prepare(messages, instruction, [], emit)
            assert 5100 < view.characters <= 6000 and view.history == messages
        assert client.calls == 0 and not events
        messages[1]["content"] += "a" * 8000
        view = await context.prepare(messages, instruction, [], emit)
        assert view.characters <= 6000 and view.wire[-1] == messages[-1]
        assert client.calls == 1 and events == ["context_summary_attempt", "context_compacted"]

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["succeeded", "invalid", "failed"])
def test_attempt_usage_is_linked_once_and_not_replayed_from_checkpoint(settings, outcome):
    client = Summarizer(outcome)
    reopen = contexts(settings, client)
    messages = [{"role": "user", "content": "Preserve the ledger."},
                {"role": "assistant", "content": "Evidence. " * 1400},
                {"role": "user", "content": "Check the amount."},
                {"role": "user", "content": "Read only.", "_steering_id": "scope"}]
    events = []

    async def emit(kind, data):
        events.append((kind, data))

    async def scenario():
        for version in ("First", "Revised"):
            messages[0]["content"] = version + " ledger."
            context = reopen(messages)
            for step in range(3):
                if step == 2:
                    context = reopen(messages)
                view = await context.prepare(messages, "Protect the source.", [], emit)
                assert view.characters <= 6000
                assert [m["content"] for m in view.wire if m["role"] == "user"][-2:] == [
                    "Check the amount.", "Read only.",
                ]

    asyncio.run(scenario())
    attempts = [data for kind, data in events if kind == "context_summary_attempt"]
    reductions = [data for kind, data in events if kind == "context_compacted"]
    assert client.calls == len(attempts) == len(reductions) == 2
    assert len({a["attempt_id"] for a in attempts}) == 2
    for attempt, reduction in zip(attempts, reductions):
        assert attempt["outcome"] == outcome
        assert attempt["attempt_id"] == reduction["summary_attempt_id"]
        assert attempt["usage"] == reduction["summary_usage"] == {
            "prompt_tokens": 43, "completion_tokens": 6, "total_tokens": 49,
        }
        assert reduction["summary_calls"] == 1
        assert reduction["summary_method"] == ("model" if outcome == "succeeded" else "extractive")
    assert "private" not in json.dumps(events)


def test_truncated_summary_response_records_measured_tokens_before_any_reduction(settings):
    sent, events = [], []

    def handle(request):
        sent.append(request)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": "private partial text"}}],
            "usage": {"prompt_tokens": 31, "completion_tokens": 5, "total_tokens": -1, "extra": "private"}})

    async def emit(kind, data):
        events.append((kind, data))

    messages = [{"role": "user", "content": "Preserve the ledger."}, {"role": "assistant", "content": "done"}]
    client = ModelClient(ModelConfig(endpoint="http://fixture"), httpx.MockTransport(handle))
    context = contexts(settings, client)(messages)
    # Build a handoff without applying it. Accounting cannot depend on a subsequent save or reduction.
    notes, method = asyncio.run(context.notes(messages, 2, 600, 6000, allow_model=True, emit=emit))
    assert method == "extractive" and "ledger" in notes
    assert len(sent) == len(events) == 1 and events[0][0] == "context_summary_attempt"
    assert events[0][1]["outcome"] == "failed"
    assert events[0][1]["usage"] == {"prompt_tokens": 31, "completion_tokens": 5}
    assert "private" not in json.dumps(events)
