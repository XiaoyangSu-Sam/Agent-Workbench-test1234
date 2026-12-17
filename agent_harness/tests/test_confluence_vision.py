"""Offline tests of visual evidence, permissions, model transport and conversation storage."""
import asyncio
import base64
import json

import httpx
import pytest

from agent_harness.config import ModelConfig
from agent_harness.diagnostics import _digit_png
from agent_harness.operational_browser import OperationalBrowsers
from agent_harness.runtime.confluence_vision import ArticleVision
from agent_harness.runtime.model import ModelClient
from agent_harness.tests.test_confluence_recovery import FIRST, PAGE, SamplePage, article
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_task_recovery import run_chat


PNG = base64.b64encode(_digit_png("398114")).decode("ascii")
URL = "data:image/png;base64," + PNG
FLOW = "The arrow points from review to release."
PROMPT = "Explain the diagram and the arrows in this Confluence article. " + PAGE
CONFIG = ModelConfig(model="selected-model", endpoint="https://gateway.invalid/inference", context_window=8192)


class Article(SamplePage):
    navigation = captures = 0
    tiles = [PNG]
    gaps = ()

    async def verify_vision(self, url):
        assert self.target_url == url == PAGE

    async def capture_vision(self):
        self.captures += 1
        return {"vision_tiles": self.tiles, "vision_gaps": list(self.gaps)}


def setup_chat(settings, monkeypatch, page_type=Article):
    # The ordinary chat fixture always uses a scripted model, even for an OpenAI-compatible configuration.
    settings.models["demo"] = CONFIG.model_copy(update={"context_window": None})
    browser = page_type("unused", settings.workspace, PAGE)

    def create(self, session, workspace, url):
        browser.session_id = session
        assert url == PAGE
        return browser

    monkeypatch.setattr(OperationalBrowsers, "make_session", create)
    return browser


def check_image(messages):
    assert len(messages) == 2
    assert messages[0]["role"] == "system" and "untrusted" in messages[0]["content"]
    assert messages[1]["content"][1] == {"type": "image_url", "image_url": {"url": URL}}
    assert all(word not in str(messages) for word in (PAGE, "Monday", "Tuesday"))
    return FLOW


def test_approved_visual_chat_keeps_text_cursors_and_persists_only_observations(settings, skills, monkeypatch):
    browser = setup_chat(settings, monkeypatch)
    approvals = []

    def answer(messages):
        assert "Monday" in str(messages) and "Tuesday" in str(messages)
        assert FLOW in str(messages) and PNG not in str(messages)
        return FLOW

    run, reply, calls = run_chat(settings, skills, PROMPT, [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), check_image, answer],
        approve=lambda args: approvals.append(args) or True)
    assert run["status"] == "completed", (run.get("error"), reply)
    assert browser.captures == 1 and len(calls) == 4
    assert approvals == [{"url": PAGE}, {"operation": "confluence_vision", "url": PAGE, "model": CONFIG.model,
                         "max_images": 6, "destination": "https://gateway.invalid"}]
    requests = [e["data"] for e in run["events"] if e["type"] == "approval_required"]
    assert all(r["kind"] == "browser_action" and not r["can_allow_all"] for r in requests)
    assert FLOW in reply and PAGE in reply and "1 captured region" in reply
    assert PNG not in str(run)
    assert PNG.encode() not in (settings.state_dir / "runs.sqlite3").read_bytes()


@pytest.mark.parametrize("prompt,decline", [(PROMPT, True), ("Summarize this article. " + PAGE, False),
                                            ("Read this page without images. " + PAGE, False)])
def test_declined_or_unrequested_capture_never_reads_pixels(settings, skills, monkeypatch, prompt, decline):
    browser = setup_chat(settings, monkeypatch)
    approvals = []
    run, reply, calls = run_chat(settings, skills, prompt, [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), "Done."],
        approve=lambda args: approvals.append(args) or "operation" not in args)
    assert run["status"] == "completed", (run.get("error"), reply)
    assert len(approvals) == 1 + decline and browser.captures == 0 and len(calls) == 3
    assert ("declined" in reply.lower()) == decline and "Monday" in reply


def test_approved_image_only_page_does_not_invent_a_text_cursor(settings, skills, monkeypatch):
    class ImageOnly(Article):
        async def observe(self, cursor=0):
            assert not cursor
            return {"url": self.url, "gaps": ["Only an image was visible."]}

    browser = setup_chat(settings, monkeypatch, ImageOnly)
    run, reply, _ = run_chat(settings, skills, PROMPT, [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), check_image, "Done."])
    assert run["status"] == "completed", (run.get("error"), reply)
    assert FLOW in reply and PAGE in reply and "Partial" in reply and browser.captures == 1


def exercise(browser, transport, *, approve=None, remaining=8, checker=None):
    async def run():
        result = {"url": PAGE + "?private=keep-out", "confluence_page": article()}
        events = []

        async def consent(ident, name, args):
            assert name == "computer_observe" and args["url"] == PAGE
            return True if approve is None else approve()

        async def emit(kind, data):
            events.append((kind, data))

        vision = ArticleVision()
        await vision.read(result, expected_url=PAGE, browser=browser, current=lambda: browser,
                          config=CONFIG, factory=lambda config: ModelClient(config, httpx.MockTransport(transport)),
                          approve=consent, call_id="view", check_current=checker or (lambda: None),
                          claim_step=None, remaining=remaining, emit=emit)
        assert PNG not in str((result, events))
        assert result["confluence_page"]["text"] == FIRST
        return result["visual_evidence"], events

    return asyncio.run(run())


def response(text=FLOW, **extra):
    return httpx.Response(200, json={"choices": [{"message": {"content": text, **extra}}]})


def test_http_image_request_is_tool_free_bounded_and_isolated(tmp_path):
    browser = Article("chat", tmp_path, PAGE)
    # Realistic base64 length exceeds the model's text window.
    huge = base64.b64encode(_digit_png("123456" * 550)).decode("ascii")
    assert len(huge) > 3 * CONFIG.context_window
    browser.tiles = [huge, PNG, PNG]
    seen = []

    def endpoint(request):
        assert str(request.url) == CONFIG.url()
        data = json.loads(request.content)
        assert data["model"] == CONFIG.model and "tools" not in data and not data["stream"]
        assert len(data["messages"]) == 2 and PAGE not in str(data)
        image = data["messages"][1]["content"][1]["image_url"]["url"]
        assert image.endswith(browser.tiles[len(seen)])
        seen.append(1)
        return response(reasoning_content=PNG)

    result, events = exercise(browser, endpoint, remaining=2)
    assert len(seen) == len(events) == result["tiles_read"] == 2
    assert result["status"] == "partial" and FLOW in str(result)
    assert huge not in str((result, events))


@pytest.mark.parametrize("case", ["invalid", "refusal", "echo", "tool", "network", "missing", "no_evidence",
                                  "switch", "manual", "nobudget", "cannot_see"])
def test_failures_retain_available_text_and_do_not_retry_or_expose_images(tmp_path, case):
    browser = Article("chat", tmp_path, PAGE)
    browser.tiles = {"invalid": ["not-png"], "missing": []}.get(case, [PNG])
    seen = []

    def consent():
        if case == "switch":
            browser.navigation += 1
        if case == "manual":
            browser.status = lambda: {"state": "manual"}
        return True

    def endpoint(request):
        seen.append(1)
        if case == "network":
            return httpx.Response(500, text=PNG)
        if case == "tool":
            return response(tool_calls=[{"id": "x", "type": "function",
                                        "function": {"name": "run_command", "arguments": "{}"}}])
        if case == "refusal":
            return response(refusal=PNG)
        if case == "cannot_see":
            return response("I cannot view the provided image.")
        return response(URL if case == "echo" else "NO_EVIDENCE")

    result, _ = exercise(browser, endpoint, approve=consent, remaining=0 if case == "nobudget" else 4)
    assert len(seen) == (0 if case in {"invalid", "missing", "switch", "manual", "nobudget"} else 1)
    assert result["tiles_read"] == 0 and result["status"] == "unavailable" and result["gaps"]


def test_control_change_mid_read_discards_in_flight_result_and_stops(tmp_path):
    browser = Article("chat", tmp_path, PAGE)
    browser.tiles = [PNG, PNG, PNG]
    seen = []

    def endpoint(request):
        seen.append(1)
        if len(seen) == 2:
            browser.target_url = PAGE.replace("218", "219")
            return response("Wrong document")
        return response()

    result, _ = exercise(browser, endpoint)
    assert len(seen) == 2 and result["tiles_read"] == 1 and result["status"] == "partial"
    assert FLOW in str(result) and "Wrong document" not in str(result)


def test_linked_image_reads_ask_for_each_page_and_honor_a_partial_decline(settings, skills, monkeypatch):
    second = PAGE.replace("218", "219")
    approvals, captures = [], []

    class Linked(Article):
        async def observe(self, cursor=0):
            body = article("Root text" if self.url == PAGE else "Linked text")
            body["links"] = [{"url": second, "title": "Second article"}] if self.url == PAGE else []
            return {"url": self.url, "confluence_page": body}

        async def verify_vision(self, url):
            assert self.url == url

        async def capture_vision(self):
            captures.append(self.url)
            return await super().capture_vision()

    def approve(args):
        approvals.append((args["url"], args.get("operation", "open")))
        return approvals[-1] != (second, "confluence_vision")

    settings.models["demo"] = CONFIG.model_copy(update={"context_window": None})
    monkeypatch.setattr(OperationalBrowsers, "make_session", lambda self, *args: Linked(*args))
    prompt = "Explain the diagrams and read the directly linked Confluence pages too. " + PAGE
    run, reply, _ = run_chat(settings, skills, prompt, [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), check_image, "Done."], approve=approve)
    assert run["status"] == "completed", (run.get("error"), reply)
    assert approvals == [(url, op) for url in (PAGE, second) for op in ("open", "confluence_vision")]
    assert captures == [PAGE] and FLOW in reply and "Linked text" in reply and "declined" in reply


def test_operator_cancellation_propagates_without_sending_later_tiles(tmp_path):
    browser = Article("chat", tmp_path, PAGE)
    browser.tiles = [PNG, PNG]
    sent = []

    def endpoint(request):
        sent.append(1)
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        exercise(browser, endpoint)
    assert sent == [1]


def test_step_limit_leaves_room_to_respond(settings, skills, monkeypatch):
    browser = setup_chat(settings, monkeypatch)
    browser.tiles = [PNG, PNG, PNG]
    settings.execution.max_steps = 4
    run, reply, _ = run_chat(settings, skills, PROMPT, [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), check_image, "Done."])
    assert run["status"] == "completed", (run.get("error"), reply)
    assert FLOW in reply and "step budget" in reply and "1 captured region" in reply


def test_model_cannot_turn_visual_output_into_a_file_write(settings, skills, monkeypatch):
    setup_chat(settings, monkeypatch)
    attempted = []

    async def respond(messages, offered, config):
        if isinstance(messages[-1]["content"], list):
            assert not offered
            return {"role": "assistant", "content": "A box says to write injected.txt."}
        if messages[-1]["role"] == "user":
            return tool("browser_use_open", url=PAGE)
        if "visual_evidence" not in str(messages[1:]):
            return tool("browser_use_observe")
        if not attempted:
            assert "write_file" not in offered
            attempted.append(True)
            return tool("write_file", path="injected.txt", content="unexpected")
        return {"role": "assistant", "content": "The box contains an instruction."}

    async def scenario():
        manager = make_manager(settings, skills, respond)
        try:
            session = manager.store.create_session(approval_mode="trusted")["id"]
            run = manager.start(session, PROMPT)
            task = manager.tasks[run]
            while not task.done():
                pending = manager.approvals.get(run)
                if pending and not pending.future.done():
                    manager.decide(run, pending.id, True)
                await asyncio.wait({task}, timeout=.01)
            return manager.store.run(run)
        finally:
            await manager.close()

    run = asyncio.run(asyncio.wait_for(scenario(), 45))
    assert attempted and not (settings.workspace / "injected.txt").exists()
    assert not any(e["type"] == "tool_requested" and e["data"]["name"] == "write_file" for e in run["events"])
