"""A status alone cannot identify the failed request component."""
import asyncio
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.connection_help import status_error
from agent_harness.runtime.model import ModelClient
from agent_harness.tests.test_agent_teams import manager_for


@pytest.mark.parametrize("body", [b"", b"PRIVATE broken body", b"<html>PRIVATE</html>",
                                  b'{"error":{"message":"PRIVATE model temperature max_tokens"}}',
                                  b'{"detail":["PRIVATE"]}', b'{"error":null}', b"\xffPRIVATE"])
def test_unknown_rejection_is_neutral_and_private(body):
    error = status_error(httpx.Response(400, headers={"x-request-id": "req-74"}), body).as_dict()
    assert (error["http_status"], error["code"], error["stage"], error["retryable"], error["request_id"]) == (
        400, "request_rejected", "http", False, "req-74")
    assert "400" in error["message"] and "unknown" in error["message"].lower()
    text = json.dumps(error)
    assert all(x not in text for x in ("PRIVATE", "settings", "request format", "model name", "temperature"))


@pytest.mark.parametrize("data, code, expected", [
    ({"code": "context_window_exceeded", "n_ctx": 8192}, "model_context_overflow", {"model_context_window": 8192}),
    ({"param": "temperature", "code": "unsupported_parameter"}, "model_parameter_unsupported",
     {"parameter": "temperature"}),
    ({"param": "max_tokens", "code": "unsupported_parameter", "message": "Use max_completion_tokens instead"},
     "output_parameter_unsupported", {"output_parameter": "max_tokens", "suggested_parameter": "max_completion_tokens"}),
    ({"message": "max_completion_tokens cannot exceed 512"}, "output_limit_rejected", {"enforced_output_limit": 512}),
])
def test_known_provider_diagnostics_stay_specific(data, code, expected):
    error = status_error(httpx.Response(400, headers={"x-request-id": "req-88"}),
                         json.dumps({"error": {**data, "request": "PRIVATE"}}).encode()).as_dict()
    assert error["code"] == code and expected.items() <= error.items()
    assert error["request_id"] == "req-88" and error["http_status"] == 400 and not error["retryable"]
    assert "PRIVATE" not in json.dumps(error)


@pytest.mark.parametrize("goal", [False, True])
def test_opaque_http_failure_precedes_tool_dispatch(settings, skills, goal):
    settings.models["demo"] = ModelConfig(endpoint="https://fixture.invalid", max_retries=2)
    attempts = []

    def reject(request):
        attempts.append(1)
        return httpx.Response(400, headers={"x-request-id": "req-55"}, json={"error": "PRIVATE upstream detail"})

    async def scenario():
        manager = manager_for(settings, skills, lambda c: ModelClient(c, httpx.MockTransport(reject)))
        try:
            session = manager.create_session()["id"]
            prompt = "Inspect the current workspace."
            rid = ((await manager.goals.handle(session, "/goal --local " + prompt))["run_id"] if goal
                   else manager.start(session, prompt))
            await manager.tasks[rid]
            run = manager.store.run(rid)
            if goal:
                assert manager.goals.get(session)["status"] == "blocked"
            return run
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert attempts == [1] and "PRIVATE" not in json.dumps(run)
    assert run["error"]["request_id"] == "req-55" and "unknown" in run["error"]["message"].lower()
    assert not any(e["type"] in {"tool_started", "approval_required", "model_retry"} for e in run["events"])
