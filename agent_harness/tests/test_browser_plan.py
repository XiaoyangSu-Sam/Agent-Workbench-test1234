"""Offline evidence, planning and lifecycle contracts across distinct page layouts."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_harness.browser_semantics import match_field, ready_for, zone
from agent_harness.browser_worker import WorkerBrowser
from agent_harness.config import BrowserPreferences, ExecutionConfig
from agent_harness.edge_controls import classify, page_edit_evidence
from agent_harness.errors import HarnessError
from agent_harness.runtime.browser_plan import delays
from agent_harness.runtime.edge_task import EdgeTask
from agent_harness.runtime.read_recovery import ReadRecovery
from agent_harness.browser_targets import product
from agent_harness.tests.test_edge_interaction import (
    PAGE, JIRA, WRITE, Work, act, certify, editing, panel, run_chat, setup,
)


def test_title_evidence_needs_structure_identity_and_editability():
    info = dict(name="", hints="", role="textbox", value="Review", expected="Review",
                editable=True, context=True, rect=(100, 80, 400, 120), viewport=(0, 0, 800, 600))
    assert match_field(**info) == "editor position and current value"
    assert zone(info["rect"], info["viewport"]) == "upper left"
    assert match_field(**{**info,"name":"Headline"}) == "label and current value"
    assert match_field(**{**info,"context":False,"hints":"article-title"}) == "field metadata and current value"
    for reject in (dict(context=False), dict(name="Suggest title"), dict(role="searchbox"),
                   dict(hints="user-comment"), dict(editable=False), dict(value="Other"),
                   dict(rect=(100, 440, 400, 490)), dict(rect=(0, 0, 700, 520))):
        assert not match_field(**{**info,**reject})
    assert classify(50005, "link", "Edit this content (E)", None, False, "confluence") == ["begin"]
    assert classify(50000, "button", "Revise document", None, True, "document") == ["begin"]
    assert not classify(50007, "listitem", "Main content", None, False, "document")


def test_page_editor_evidence_does_not_infer_from_position_or_unrelated_labels():
    link = PAGE.split("/218")[0] + "/edit-v2/218"
    assert page_edit_evidence(PAGE, "", "", link) == "same-page editor link"
    assert page_edit_evidence(PAGE, "Pencil icon", "Edit this page (E)", "") == "Edit tooltip"
    for label in ("Edit E", "Edit this content (keyboard shortcut: E)"):
        assert classify(50005, "link", label, None, False, "confluence") == ["begin"]
    for label in ("Share", "Copy link", "Version history", "Edit comment", "More actions"):
        assert not page_edit_evidence(PAGE, label, "Edit", link)
    for target in (link+"9", link.replace("example", "different"), PAGE+"/history"):
        assert page_edit_evidence(PAGE, "Edit", "", target) == "conflict"


@pytest.mark.parametrize("route", ["begin", "menu", "missing", "stalled"])
def test_editor_recovery_never_dispatches_an_expired_reference_or_creates_a_question(settings, skills, monkeypatch, route):
    direct = route != "missing"
    pages = setup(settings, monkeypatch)
    read = Work.observe
    inspections = []

    async def article(self, cursor=0):
        result = await read(self, cursor)
        result["confluence_page"]["revision"] = "stable"
        return result

    async def control(self, payload):
        assert payload["action"] == "inspect"
        inspections.append(payload)
        labels = [("More actions", "menu"), ("Version history","history")]
        if direct:
            labels.extend([("Edit this page (E)", "begin"), ("Page actions", "menu")])
        rows = [dict(id=n, label=name, key=name, role="button", visible=True, actions=[action])
                for n,(name,action) in enumerate(labels,26)]
        return dict(controls=rows, panel_revision="same", excerpt="")

    monkeypatch.setattr(Work, "observe", article)
    monkeypatch.setattr(Work, "work_control", control)
    monkeypatch.setattr("agent_harness.runtime.edge_task.delays", lambda goal: (0,))
    run, reply, _ = run_chat(settings, skills, f"Read this {PAGE} and add a period to the page title", [
        ("computer_open", dict(url=PAGE)), ("computer_observe", {}), ("computer_observe", {"panel":True}),
        ("computer_act", dict(action="history", element=27, observation=99)),
        ("computer_act", dict(action=route, element=28 if route=="begin" else 29, observation=2))
        if route in {"begin", "menu"} else ("ask_user", {"question":"Would you like me to try anything else?"}),
        ("ask_user", {"question":"Would you like me to try anything else?"}),
    ], approve=lambda a:"action" not in a)
    requests = [e["data"]["arguments"] for e in run["events"] if e["type"]=="approval_required"]
    assert not any(e["type"]=="needs_input" for e in run["events"])
    assert not pages[PAGE].actions and len(inspections) == 2, (run.get("error"), reply, requests)
    if route in {"begin","menu"}:
        assert requests[-1] == dict(action=route, element=28 if route=="begin" else 29, observation=2)
        assert run["error"]["code"] == "approval_denied"
    else:
        assert len(requests) == 1 and "Edit control" in reply
        assert run["status"] == "blocked"


def test_an_additional_document_requires_an_explicit_request_and_exact_opt_in():
    url = "https://example.invalid/notes/brief"
    config = ExecutionConfig(work_edge_documents=[url])
    prefs = BrowserPreferences(interaction="full")
    task = EdgeTask("Revise the title " + url, prefs, config.work_edge_documents)
    assert task.full and task.title_only and task.should_attach(url) and task.needs_article(url)
    assert not task.should_attach(url+"-copy")
    assert not EdgeTask("Revise the title " + url, prefs).should_attach(url)
    assert not EdgeTask("Revise the title", prefs, [url]).should_attach(url)
    read = task.reading(url)
    read.refresh({"computer_open"}, "")
    assert "confluence" not in read.guidance().lower()
    for invalid in (url+"?q=x", url+"#a", url+"*", url.replace("https:", "http:"),
                    url.replace("//", "//fake@"), url.replace("/notes/", "/login/")):
        with pytest.raises(ValueError):
            ExecutionConfig(work_edge_documents=[invalid])


@pytest.mark.parametrize("path", ["/projects/91", "/guide/wiki/example", "/display/room/2",
                                  "/docs/how-to-use-confluence", "/wiki/Paris", "/secure/help"])
def test_generic_pages_do_not_inherit_a_product_or_an_earlier_article(path):
    url = "https://docs.example.invalid" + path
    assert not product(url)
    request = ReadRecovery.for_request("Read this page " + url, {"computer_open"}, PAGE)
    assert request and request.kind == "browser result" and request.expected_url == url
    task = EdgeTask("Edit the title " + url, BrowserPreferences(interaction="full"))
    assert not task.should_attach(PAGE)



def test_wait_for_the_requested_field_ignores_body_and_busy_snapshots(tmp_path, monkeypatch):
    browser, task, request = editing(tmp_path)
    certify(task, request)
    task.begun = True
    panel(task)
    item = dict(id=1, visible=True, label="Page title", role="textbox", actions=["fill"], key="a")
    view = dict(panel_revision="v", excerpt="", task_tab="one", visual_binding="view", controls=[item], field_matches=1)
    body = {**view, "controls":[dict(item, label="Body", actions=["append"])]}
    assert ready_for(body,"editor") and not ready_for(body,"title")
    browser.work_control = AsyncMock(side_effect=[body, dict(view,busy=True), view, dict(view,task_tab="two")])
    monkeypatch.setattr("agent_harness.runtime.edge_task.asyncio.sleep", AsyncMock())
    assert task.fallback()[0] == "computer_wait"
    report = asyncio.run(task.wait(0, "title"))
    assert report["ready"] and report["plan"]["goal"] == "title"
    assert browser.work_control.await_count == 3
    assert all(x.args[0]["field_anchor"] == "Guide" for x in browser.work_control.await_args_list)
    with pytest.raises(HarnessError, match="different tab"):
        asyncio.run(task.inspect())
    assert task.panel is None


def test_duplicate_fields_or_unfinished_page_cannot_authorize_title_or_submit(tmp_path):
    _, task, request = editing(tmp_path)
    certify(task, request)
    task.begun = True
    panel(task, ("Page title","fill"), ("Publish","submit"))
    for fields in ({}, {"Page title":"Guide."}):
        task.fields = fields
        for count in (2, 0):
            task.panel[1]["field_matches"] = count
            assert not task.report()["controls"]
        task.panel[1].update(field_matches=1, busy=True)
        assert not task.report()["controls"]
        task.panel[1]["busy"] = False
        assert len(task.report()["controls"]) == 1


def test_native_editor_needs_both_tab_and_document_identity(tmp_path):
    _, task, request = editing(tmp_path)
    certify(task, request)
    panel(task, ("Edit","begin"))
    for tab, document in [(None,None),("first",None),(None,"a")]:
        task.panel[1].update(task_tab=tab,visual_binding=document)
        assert not task.report()["controls"]
    task.panel[1].update(task_tab="first",visual_binding="a")
    assert task.report()["controls"][0]["actions"] == ["begin"]


def test_wait_budget_cannot_reopen_persistently_loading_editor(tmp_path, monkeypatch):
    browser, task, request = editing(tmp_path)
    certify(task, request)
    task.begun = True
    panel(task)
    browser.work_control = AsyncMock(return_value=dict(panel_revision="r", excerpt="", controls=[], busy=True))
    monkeypatch.setattr("agent_harness.runtime.edge_task.asyncio.sleep", AsyncMock())
    assert task.fallback()[0] == "computer_wait"
    assert not asyncio.run(task.wait(0, "title"))["ready"]
    assert browser.work_control.await_count == len(delays("title"))
    assert not task.fallback()


@pytest.mark.parametrize("sent", [True, False, None])
def test_only_a_proven_pre_input_refusal_can_recover(tmp_path, sent):
    browser, task, request = editing(tmp_path)
    certify(task, request)
    task.begun = True
    panel(task, ("Page title","fill"))
    browser.work_control = AsyncMock(side_effect=HarnessError("browser_input_refused","changed","browser",input_sent=sent))
    with pytest.raises(HarnessError):
        asyncio.run(task.act(**act(0, "fill", "Guide.")[1]))
    assert not task.fields and browser.work_control.await_count == 1
    assert task.draft_uncertain == (sent is not False)
    assert task.plan.reobserve == (sent is False)
    if sent is False:
        assert task.fallback()[0] == "computer_observe"
    else:
        assert task.fallback() is None


def test_stalled_suggestions_wait_then_one_reviewed_full_search(tmp_path):
    browser = Work("test",tmp_path,PAGE)
    task = EdgeTask('From this team summary find the article "Release plan" ' + PAGE, BrowserPreferences())
    assert task.should_attach(PAGE)
    task.bind(browser, lambda:browser)
    panel(task, ("Search", "quick_search"), ("Search", "search"))
    assert not task.fallback()
    task.last_query = task.requested_name
    assert task.fallback()[0] == "computer_wait"
    args = dict(action="search",observation=0,element=2,value=task.requested_name)
    assert task.resolve(args) and task.needs_approval(args)
    assert args["value"] == task.requested_name and task.fallback() is None


def test_slow_worker_detaches_without_terminating_descendants(tmp_path):
    worker = WorkerBrowser("test", tmp_path, PAGE, "python", "playwright")
    worker.process = SimpleNamespace(stdin=Mock(),wait=AsyncMock(side_effect=TimeoutError))
    asyncio.run(worker.close())
    assert worker.closed and worker.detached
    worker.process.stdin.close.assert_called_once()


def test_premature_answer_still_requests_review_for_one_explicit_target(settings, skills, monkeypatch):
    pages = setup(settings,monkeypatch)
    run, _, _ = run_chat(settings,skills,"Create a Jira issue " + JIRA,
                         ["I cannot find an editor.",*WRITE[1:]])
    assert run["status"] == "completed" and pages[JIRA].actions == ["begin","fill","submit"]
    assert len([e for e in run["events"] if e["type"] == "approval_required"]) == 4


@pytest.mark.parametrize("status", [True,False,None])
def test_profile_link_requires_ordinary_windows_privileges(monkeypatch, status):
    from agent_harness import work_edge
    session = SimpleNamespace(executable="msedge",entry_url=PAGE,profile="",use_tab=True)
    monkeypatch.setattr(work_edge.sys,"platform","win32")
    monkeypatch.setattr(work_edge,"edge_windows",lambda _: {(10, 15)})
    monkeypatch.setattr(work_edge,"elevated",lambda pid: status if pid == 15 else False)
    launch = Mock()
    monkeypatch.setattr(work_edge.subprocess,"Popen",launch)
    if status is False:
        asyncio.run(work_edge.WorkEdgeBrowser._launch_link(session))
        launch.assert_called_once()
    else:
        with pytest.raises(HarnessError,match="normal privileges"):
            asyncio.run(work_edge.WorkEdgeBrowser._launch_link(session))
        launch.assert_not_called()


def test_pre_input_refusal_in_chat_reobserves_before_reviewing_again(settings, skills, monkeypatch):
    pages = setup(settings,monkeypatch)
    original = Work.work_control
    calls = []

    async def control(self, payload):
        calls.append(payload["action"])
        if payload["action"] == "begin" and calls.count("begin") == 1:
            raise HarnessError("browser_input_refused","Changed before input","browser",input_sent=False)
        return await original(self,payload)

    monkeypatch.setattr(Work,"work_control",control)
    run, _, _ = run_chat(settings,skills,"Create a Jira issue "+JIRA,[
        *WRITE[:3],act(2,"begin"),act(3,"fill","Review"),act(4,"submit"),"Created DEMO-761."])
    assert run["status"] == "completed", (run.get("error"),calls)
    assert calls[:4] == ["inspect","begin","inspect","begin"]
    assert pages[JIRA].actions == ["begin","fill","submit"]
    assert len([e for e in run["events"] if e["type"] == "approval_required"]) == 5




def test_browser_goal_cannot_imply_a_source_trial_or_erase_a_real_one():
    from agent_harness.runtime.feature_delivery import FeatureDelivery
    outcome = SimpleNamespace(feature=None, unplanned=[])
    coding = SimpleNamespace(request="Add a period to its title and preserve the body.",outcome=outcome)
    def feature(browser):
        return FeatureDelivery(coding, True, None, None, None, browser_only=browser)
    assert not feature(True).required
    outcome.unplanned = ["example.py"]
    assert feature(True).required
    outcome.unplanned = []
    coding.request = "Add a new feature to the menu and preserve the existing button."
    assert feature(False).required
    outcome.feature = {"owner":"example.py"}
    assert feature(True).required
