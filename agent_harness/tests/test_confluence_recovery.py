"""Ordinary chat, article evidence and bounded continuation with fictional page observations."""
import asyncio
import json

import pytest

from agent_harness.errors import HarnessError
from agent_harness.operational_browser import OperationalBrowser, OperationalBrowsers
from agent_harness.runtime.read_recovery import ReadRecovery
from agent_harness.tests.test_goals import make_manager
from agent_harness.tests.test_task_recovery import run_chat


PAGE = "https://example.invalid/wiki/spaces/OPS/pages/218/Release+guide"
TOOLS = {"computer_open", "computer_observe"}
FIRST = "The release starts on Monday.\n"
LAST = "The support team confirms on Tuesday."


def article(text=FIRST, cursor=0, following=None, gaps=()):
    return {"title": "Release guide", "text": text, "cursor": cursor, "next_cursor": following,
            "partial": bool(gaps), "gaps": list(gaps)}


def observe(read, page, *, url=PAGE, cursor=0, call_id=None, **extra):
    result = {"url": url, "confluence_page": page, **extra}
    read.record("computer_observe", {"ok": True, "result": result}, {"cursor": cursor}, browser_url=PAGE,
                call_id=call_id)


@pytest.mark.parametrize("wording,active", [
    (f"Summarize this Confluence page in three points: {PAGE}", ""),
    (f"请用三点概括这篇 Confluence 文章。{PAGE}", ""),
    ("Read the current Confluence page.", PAGE),
    ("Summarize the Confluence page.", PAGE),
    ("请读一下当前页面，讲了什么？", PAGE),
    ("Summarise this page in under 100 words.", PAGE),
    ("Scan the attached article.", PAGE),
    ("Summarize this page in one paragraph.", PAGE),
])
def test_page_read_binds_only_the_requested_or_attached_article(wording, active):
    read = ReadRecovery.for_request(wording, TOOLS, active)
    assert read.kind == "browser Confluence page" and read.expected_url == PAGE
    assert read.routes == (("computer_observe",) if active else ("computer_open",))


def test_missing_link_does_not_authorize_an_unrelated_window_and_resumes_with_supplied_link():
    read = ReadRecovery.for_request("Summarize this Confluence page.", TOOLS, "https://example.invalid/browse/OPS-1")
    assert not read.routes and "link" in read.failure()
    with pytest.raises(HarnessError):
        read.validate_target("computer_open", {"url": PAGE}, "", {})
    messages = [{"role": "assistant", "_pending_read": read.pending_request()}, {"role": "user", "content": PAGE}]
    resumed = ReadRecovery.resume_after_input(messages, TOOLS, "")
    assert resumed.expected_url == PAGE and resumed.routes == ("computer_open",)
    resumed = resumed.corrected_target(f"Actually, use {PAGE.replace('218', '219')} instead.", TOOLS, PAGE)
    assert resumed.kind == read.kind and not resumed.matches_browser(PAGE)


def test_read_requires_page_identity_article_body_and_contiguous_cursors():
    read = ReadRecovery.for_request(f"Summarize {PAGE}", TOOLS, PAGE)
    for invalid in (None, {}, article(" "), {"title": "Guide"}, article("Last", 400), article(following=0)):
        observe(read, invalid, text="Navigation")
        assert not read.confirmed and not read.read_fallback()
    for url in (PAGE.replace("218", "219"), PAGE.replace("example.", "other."), "https://example.invalid/dashboard"):
        observe(read, article(), url=url)
        assert not read.confirmed
    for flag in ("busy", "needs_login", "sign_in"):
        observe(read, article(), **{flag: True})
        assert not read.confirmed
    read.record("computer_observe", {"ok": True, "result": {"url": PAGE, "section": {"passage": FIRST}}},
                {"heading": "Start"}, browser_url=PAGE)
    assert not read.confirmed and read.read_fallback() == ("computer_observe", {})
    observe(read, article(following=len(FIRST)))
    assert not read.confirmed and read.read_fallback() == ("computer_observe", {"cursor": len(FIRST)})
    observe(read, article(LAST, len(FIRST) + 1), cursor=len(FIRST))
    assert not read.confirmed and not read.read_fallback()
    observe(read, dict(article(following=len(FIRST)), revision="before"))
    observe(read, dict(article(LAST, len(FIRST)), revision="after"), cursor=len(FIRST))
    assert not read.confirmed and "changed" in read.failure()


@pytest.mark.parametrize("content", [json.dumps({"_bat_compacted": {}}), "{", None])
def test_partial_read_and_compacted_history_keep_scope_and_do_not_repeat_query_parameters(content):
    requested = PAGE + "?session=hidden#bookmark"
    read = ReadRecovery.for_request(f"Read {requested}", TOOLS, PAGE)
    observe(read, article(gaps=["A diagram is unavailable."]), call_id="first", url=requested)
    assert read.confirmed
    read.check_page_context([{"role": "tool", "tool_call_id": "first", "content": content}])
    summary = read.answer_with_source(f"Start on Monday. {requested}")
    assert "Partial" in summary and "diagram" in summary and "context" in summary
    assert read.observed["confluence_coverage"] == "partial"
    assert "Start on Monday." in summary and PAGE in summary and "hidden" not in summary


class SamplePage:
    observe_only = True

    def __init__(self, session, workspace, url):
        self.session_id, self.workspace, self.url = session, workspace, url
        self.entry_url = self.target_url = url

    def status(self):
        return {"url": self.url, "state": "agent", "read_only": True}

    async def open(self, **kwargs):
        pass

    async def observe(self, cursor=0):
        assert cursor in {0, len(FIRST)}
        body = article(following=len(FIRST)) if cursor == 0 else article(LAST, cursor)
        return {"url": self.url, "confluence_page": body}

    async def close(self):
        pass


@pytest.mark.parametrize("mode", ["native", "json"])
def test_chat_continues_an_approved_read_before_requesting_the_summary(settings, skills, monkeypatch, mode):
    monkeypatch.setattr(OperationalBrowsers, "make_session", lambda self, *args: SamplePage(*args))
    summary = "Monday is the start date. Support follows up on Tuesday."

    def summarize(messages):
        wire = str(messages)
        assert "release starts on Monday" in wire and "confirms on Tuesday" in wire
        return summary

    steps = [("computer_open", {"url": PAGE}), ("computer_observe", {}), summarize]
    run, reply, calls = run_chat(settings, skills, f"请总结这篇文章。{PAGE}", steps, mode=mode)
    assert run["status"] == "completed", (run.get("error"), reply)
    assert summary in reply and PAGE in reply and "Partial" not in reply and len(calls) == 3
    requests = [e["data"] for e in run["events"] if e["type"] == "tool_requested"]
    assert [r["name"] for r in requests] == ["computer_open", "computer_observe", "computer_observe"]
    assert requests[-1]["arguments"] == {"cursor": len(FIRST)}


def test_step_budget_forces_a_partial_reply(settings, skills, monkeypatch):
    monkeypatch.setattr(OperationalBrowsers, "make_session", lambda self, *args: SamplePage(*args))
    settings.execution.max_steps = 3
    run, reply, _ = run_chat(settings, skills, f"Summarize this page: {PAGE}", [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), "Done."])
    assert run["status"] == "completed", (run.get("error"), reply)
    assert "Partial" in reply and "step budget" in reply and FIRST in reply and LAST not in reply and PAGE in reply


def test_page_continuation_with_an_explicit_outcome_keeps_the_original_approval(settings, skills, monkeypatch):
    monkeypatch.setattr(OperationalBrowsers, "make_session", lambda self, *args: SamplePage(*args))
    approvals = []

    def completed(messages):
        last = json.loads(messages[-1]["content"])
        assert last["result"]["confluence_page"]["text"] == LAST
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": 1, "receipt": last["receipt"], "observation": LAST}]}

    steps = [("report_task_outcome", {"status": "working", "goal": "Read the article.",
                                      "criteria": ["Confirm when support follows up."]}),
             ("computer_open", {"url": PAGE}), ("computer_observe", {}), completed, LAST]
    run, reply, _ = run_chat(settings, skills, f"Read {PAGE} and confirm when support follows up.", steps,
                             approve=lambda args: approvals.append(args) or True)
    assert run["status"] == "completed", (run.get("error"), reply)
    assert approvals == [{"url": PAGE}] and LAST in reply and PAGE in reply


def test_short_link_keeps_the_specific_edge_confirmation_in_chat(settings, skills, monkeypatch):
    url = "https://example.invalid/wiki/x/short"

    class ConfirmArticle(SamplePage):
        def status(self):
            return {"url": self.url, "state": "manual", "work_edge": True,
                    "reason": "Confirm that the short link opened the intended article, then select Return to Agent."}

        async def watch_sign_in(self):
            pass

    monkeypatch.setattr(OperationalBrowsers, "make_session", lambda self, *args: ConfirmArticle(*args))
    run, reply, _ = run_chat(settings, skills, f"Summarize {url}", [("computer_open", {"url": url})])
    assert run["status"] == "needs_input"
    assert "Confirm that the short link" in reply and reply.count("Return to Agent") == 1


def test_chat_resumes_after_simulated_sign_in_and_reads_rendered_body(settings, skills, monkeypatch):
    playwright = pytest.importorskip("playwright.async_api")
    launch = playwright.BrowserType.launch
    signed_in = False
    model_calls = []
    objective = f"Summarize this Confluence page in two points: {PAGE}"

    async def headless(browser, **kwargs):
        return await launch(browser, **{**kwargs, "headless": True})

    async def fixture(self, route):
        if route.request.url != PAGE:
            await route.abort()
            return
        html = "<h1>Sign in</h1><input type=password>"
        if signed_in:
            html = ("<nav>Menu only</nav><main><h1>Release guide</h1><h2>Start</h2><p>" + FIRST +
                    "</p><p>" + "A" * 5100 + "</p><h2>Ownership</h2><p>" + LAST + "</p></main>")
        await route.fulfill(status=200, content_type="text/html", body=html)

    async def model(messages, names, config):
        model_calls.append(messages)
        if len(model_calls) == 1:
            return {"role": "assistant", "content": "Should I use Browser Use for this page?"}
        body = str(messages)
        assert objective in body and FIRST.strip() in body and LAST in body and "Menu only" not in body
        return {"role": "assistant", "content": "1. Start on Monday.\n2. Support confirms on Tuesday."}

    monkeypatch.setattr(playwright.BrowserType, "launch", headless)
    monkeypatch.setattr(OperationalBrowsers, "uses_work_edge", lambda self, url: False)
    monkeypatch.setattr(OperationalBrowser, "route_request", fixture)

    async def scenario():
        nonlocal signed_in
        manager = make_manager(settings, skills, model)
        sid = manager.create_session()["id"]

        async def wait(run):
            await asyncio.wait_for(manager.tasks[run], 35)
            return manager.run(run)

        try:
            first = manager.start(sid, objective)
            assert (await wait(first))["status"] == "needs_input"
            approved = manager.supplement(sid, first, "wiki-open", "OK, use Browser Use")["run_id"]
            ready = await wait(approved)
            if "installed Microsoft Edge channel could not be found" in str(ready.get("error")):
                pytest.skip("The browser fixture requires the installed Edge channel.")
            assert ready["status"] == "needs_input", ready.get("error")
            assert manager.pending_input(manager.store.session(sid))["browser_read"]["action"] == "sign_in"
            signed_in = True
            await manager.operational_browsers.current(sid, settings.workspace).page.goto(PAGE)
            run = await wait(manager.return_to_browser_read(sid, approved))
            assert run["status"] == "completed", run.get("error")
            final = manager.store.session(sid)["messages"][-1]["content"]
            assert "Start on Monday." in final and "confirms on Tuesday." in final and PAGE in final
            assert len(model_calls) == 2
        finally:
            await manager.close()

    asyncio.run(scenario())
