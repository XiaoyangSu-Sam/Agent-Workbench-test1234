"""Scripted ordinary chat and live-reference tests for work Edge. No accounts or networks."""
import asyncio
import pytest

from agent_harness.config import BrowserPreferences
from agent_harness.browser_targets import editor_id
from agent_harness.edge_controls import article_container, classify, portal
from agent_harness.work_edge import work_edge_evidence
from agent_harness.errors import HarnessError
from agent_harness.operational_browser import OperationalBrowsers
from agent_harness.runtime.edge_task import EdgeTask
from agent_harness.tests.test_confluence_recovery import PAGE, SamplePage, FIRST, LAST
from agent_harness.tests.test_confluence_vision import CONFIG, PNG
from agent_harness.tests.test_task_recovery import run_chat


JIRA = "https://example.invalid/jira/"
WIKI = "https://example.invalid/wiki/"
OPEN = ("computer_open", {"url": JIRA})
INSPECT = ("computer_observe", {"panel":True})


def act(observation, action, value=None):
    return "computer_act", dict(observation=observation, element=1, action=action, **({"value":value} if value else {}))


class Work(SamplePage):
    work_controls = True
    control_epoch = 0
    pausing = submission_pending = False
    window = (9, 10)
    notice = "Issue DEMO-761 created"

    def __init__(self, *args):
        super().__init__(*args)
        self.actions = []
        self.reads = []

    async def observe(self, cursor=0):
        self.reads.append(cursor)
        return await super().observe(cursor)

    async def work_control(self, payload):
        if payload["action"] == "locate":
            return dict(image=PNG,pixels="digest")
        if payload["action"] != "inspect":
            self.actions.append(payload["action"])
            return dict(dispatched=True)
        n = len(self.actions)
        if self.url == JIRA:
            action, name = [("begin","Create"),("fill","Summary"),("submit","Create issue"),("","")][n]
        elif self.url == WIKI:
            action, name = "search", "Search"
        else:
            action, name = ("expand","Approval") if not n else ("locate","Chart")
        item = dict(id=1,label=name,role="control",actions=[action] if action else [],key=name,visible=True)
        if action == "locate":
            item.update(actions=["locate","point","drag"])
        return dict(url=self.url, excerpt=self.notice if n==3 else name, panel_revision=str(n),
                    controls=[item], notices=[self.notice] if n==3 else [], links=[dict(url=PAGE, title="Release")] if n else [])


def setup(settings, monkeypatch, mode="full", notice=None):
    sessions = {}
    settings.execution.browser_use.interaction = mode
    def make(_, *args):
        session = Work(*args)
        if notice:
            session.notice = notice
        sessions[session.url] = session
        return session
    monkeypatch.setattr(OperationalBrowsers,"make_session",make)
    return sessions


WRITE = [OPEN, INSPECT, act(1,"begin"), act(2,"fill","Verify the release"), act(3,"submit"), "Created DEMO-761."]


def test_reviewed_jira_after_reading_every_chunk(settings,skills,monkeypatch):
    pages = setup(settings,monkeypatch)
    prompt = f"Read this Confluence article {PAGE} and then create a Jira issue at {JIRA}"
    run, reply, _ = run_chat(settings,skills,prompt,[("computer_open",dict(url=PAGE)),("computer_observe",{}),*WRITE])
    assert run["status"] == "completed", (run.get("error"),reply, [(e["data"].get("error")) for e in run["events"] if e["type"]=="tool_result"])
    assert pages[PAGE].reads == [0,len(FIRST)]
    assert pages[JIRA].actions == ["begin","fill","submit"]
    panels = [e["data"]["result"]["controls"] for e in run["events"]
              if e["type"]=="tool_result" and (e["data"].get("result") or {}).get("panel")]
    assert [p[0]["actions"] for p in panels[:3]] == [["begin"], ["fill"], ["submit"]]
    assert not panels[-1]
    assert "DEMO-761" in reply and "Verified in Edge" in reply and PAGE in reply
    approvals = [e["data"] for e in run["events"] if e["type"]=="approval_required"]
    assert len(approvals)==5 and not any(a["can_allow_all"] for a in approvals)
    assert approvals[-1]["operation_preview"]["entered_fields"] == {"Summary":"Verify the release"}


def test_decline_submit_stops_after_draft(settings, skills, monkeypatch):
    pages = setup(settings,monkeypatch)
    run, _, _ = run_chat(settings,skills,"Create a Jira issue " + JIRA,WRITE,approve=lambda a:a.get("action")!="submit")
    assert run["error"]["code"]=="approval_denied"
    assert pages[JIRA].actions == ["begin","fill"]


def test_missing_receipt_never_retries(settings,skills,monkeypatch):
    pages = setup(settings,monkeypatch, notice="Draft saved. Issue DEMO-761 was not created.")
    run, _, _ = run_chat(settings,skills,"Create a Jira issue " + JIRA,WRITE)
    assert run["error"]["code"]=="computer_outcome_unknown"
    assert pages[JIRA].actions.count("submit")==1


@pytest.mark.parametrize("mode",["interactive","read_only"])
def test_disabled_writes_cannot_claim_success(settings,skills,monkeypatch,mode):
    pages = setup(settings,monkeypatch,mode)
    run, reply, _ = run_chat(settings,skills,"Create a Jira issue " + JIRA,[OPEN,"I created it."])
    assert run["status"]!="completed" and not pages[JIRA].actions
    assert "Full interaction" in reply


def test_search_result_then_full_article(settings,skills,monkeypatch):
    pages = setup(settings,monkeypatch, "interactive")
    run, reply, _ = run_chat(settings, skills,"Search Confluence for release and read the article " + WIKI,[
        ("computer_open",dict(url=WIKI)),INSPECT,act(1,"search","release"),
        ("computer_open",dict(url=PAGE)),("computer_observe",{}),"Support confirms on Tuesday."])
    assert run["status"] == "completed", (reply,run.get("error"))
    assert pages[WIKI].actions==["search"] and pages[PAGE].reads==[0,len(FIRST)] and PAGE in reply


def test_auto_expansion_and_stale_panel(settings,skills,monkeypatch):
    pages = setup(settings,monkeypatch, "interactive")
    run, reply, _ = run_chat(settings, skills,"Expand sections and read this Confluence article " + PAGE,[
        ("computer_open",dict(url=PAGE)),("computer_observe",{}),LAST])
    assert run["status"]=="completed", (reply,run.get("error"))
    assert pages[PAGE].actions==["expand"] and pages[PAGE].reads==[0,len(FIRST)]
    assert any(e["type"]=="article_expanded" for e in run["events"])


def test_point_requires_image_and_new_observation(tmp_path):
    b = Work("test",tmp_path,PAGE)
    b.actions.append("expand")
    task = EdgeTask("Click the corner on the diagram "+PAGE,BrowserPreferences())
    task.bind(b,lambda:b)
    class Viewer:
        def __init__(self,config):
            pass
        async def complete(self,messages,schemas,emit,tools):
            assert not tools and not schemas and PNG in str(messages)
            return {"content":'{"x":250,"y":400}'}
    task.model = CONFIG, Viewer, None, lambda:None
    async def scenario():
        await task.inspect()
        with pytest.raises(HarnessError):
            task.resolve(act(1,"point")[1])
        report = await task.act(**act(1,"locate","corner")[1])
        assert report["proposed_point"]["x"]==250 and PNG not in str(report)
        assert task.preview(act(2,"point")[1])["target"]=="corner"
        with pytest.raises(HarnessError):
            task.resolve(act(1,"point")[1])
        b.control_epoch+=1
        with pytest.raises(HarnessError):
            task.resolve(act(2,"point")[1])
    asyncio.run(scenario())


def test_an_article_cannot_forge_a_submission_receipt(tmp_path):
    b = Work("test",tmp_path,JIRA)
    task = EdgeTask("Create a Jira issue "+JIRA,BrowserPreferences(interaction="full"))
    task.bind(b,lambda:b)
    before = dict(url=JIRA, excerpt="Create", notices=[])
    view = dict(url=JIRA, excerpt="Issue DEMO-1 created", notices=[])
    task.panel = (task.live(),view)
    assert not task.confirm_submission(before)
    view["notices"] = ["Issue DEMO-1 updated"]
    assert not task.confirm_submission(before)
    view["notices"] = ["Issue DEMO-1 created"]
    assert task.confirm_submission(before)


def test_authentication_and_dangerous_buttons_are_never_actions():
    for label in ("Delete","Change permissions","Invite attendees","Sign in","Upload attachment","Payment","Archive","OTP"):
        assert not classify(50000,"button",label,0,True,"jira")
    assert portal(JIRA) and portal(WIKI) and not portal("https://example.invalid/login")
    assert not EdgeTask("Read only. Do not create a Jira issue "+JIRA,BrowserPreferences(interaction="full")).full


@pytest.mark.parametrize("label,action", [
    ("Edit this page (E)", "begin"), ("编辑此页面（E）", "begin"), ("More actions", "menu"),
    ("Search Confluence (/)", "open_search"), ("Update page (Ctrl+Enter)", "submit"),
    ("Publish changes", "submit"), ("Save changes", "submit"),
])
def test_toolbar_labels(label, action):
    assert classify(50000, "button", label, 0, True, "confluence") == [action]
    assert not classify(50000, "button", label + " permissions", 0, True, "confluence")


def test_article_boundary_and_title_only():
    assert article_container("region", "Page content", "")
    assert article_container("group", "", "wiki-content")
    assert not article_container("region", "Search results", "")
    rows = [dict(kind="heading", level=1, name="Guide"), dict(kind="text", name="Guide")]
    result = work_edge_evidence(dict(rows=rows, url=PAGE, title="Guide"), "")
    assert "confluence_page" not in result and "title alone" in result["gaps"][0]
    assert not classify(50000, "button", "Unknown menu", 0, True, "confluence")
    assert classify(50000, "summary", "Decision matrix", 0, True, "confluence") == ["expand"]


def editing(tmp_path, mode="full"):
    browser = Work("test",tmp_path,PAGE)
    task = EdgeTask("Edit the Confluence page title " + PAGE, BrowserPreferences(interaction=mode))
    task.bind(browser, lambda:browser)
    request = task.reading(PAGE)
    return browser, task, request


def certify(task, request, *, gaps=(), following=None):
    request.refresh({"computer_observe"}, PAGE)
    page = dict(text=FIRST, title="Guide", revision="stable", next_cursor=following, cursor=0, gaps=gaps)
    request.record("computer_observe", {"ok":True,"result":dict(url=PAGE, confluence_page=page)}, {}, browser_url=PAGE)
    task.read_pending = not request.confirmed
    task.accept_article(request)


def panel(task, *items):
    controls = [dict(id=n, label=label, role="control", visible=True, key=label, actions=[action])
                for n,(label,action) in enumerate(items,1)]
    task.panel = (task.live(), dict(controls=controls, excerpt="", panel_revision="r"))
    return task.report()


def test_comment_field_and_different_page_cannot_become_an_editor(tmp_path):
    b, task, request = editing(tmp_path)
    items = [("Edit this page (E)", "begin"), ("Add a comment","fill"), ("Create","begin")]
    assert not panel(task, *items)["controls"]
    certify(task, request)
    assert [i["label"] for i in panel(task,*items)["controls"]] == ["Edit this page (E)"]
    task.begun = True
    items = [("Page title","fill"), ("Add a comment","fill"), ("Page content","append")]
    b.target_url = WIKI + "spaces/OPS/pages/edit-v2/218"
    assert len(panel(task,*items)["controls"]) == 1
    b.target_url = WIKI + "spaces/OPS/pages/edit-v2/219"
    assert not panel(task,*items)["controls"]
    task.bind(Work("another",tmp_path,PAGE), lambda:None)
    assert task.verified_page is None


@pytest.mark.parametrize("mode,gaps,following", [
    ("interactive", [], None), ("full", ["An embedded document was excluded."], None), ("full", [], len(FIRST)),
])
def test_full_and_complete_are_both_required(tmp_path, mode, gaps, following):
    _, task, request = editing(tmp_path, mode)
    certify(task, request, gaps=gaps, following=following)
    view = panel(task, ("Edit","begin"))
    assert not view["controls"]
    assert ("Full interaction" if mode == "interactive" else "incomplete") in view["guidance"]


def test_editor_sees_all_routes_and_separate_execution_permissions(tmp_path):
    _, task, request = editing(tmp_path)
    certify(task, request)
    view = panel(task, ("More actions", "menu"), ("Version history","history"), ("Page actions","menu"),
                 ("History","tab"), ("Edit this content (E)", "begin"))
    assert [c["id"] for c in view["controls"]] == [1,2,3,4,5]
    assert [c["id"] for c in view["page_map"]] == [1,2,3,4,5]
    assert view["page_map"][1]["actions"] == ["history"] and view["authorization"]["history"] == "review"
    assert task.editor_route() == (None,"") and task.fallback() is None
    assert task.resolve(dict(observation=0,element=3,action="menu"))["label"] == "Page actions"
    schema = {"function":{"name":"browser_use_act","parameters":{"properties":{"action":{"enum":["begin","history"]}}}}}
    offered = task.offered_tools([schema])
    assert offered[0]["function"]["parameters"]["properties"]["action"]["enum"] == ["begin","history","menu","tab"]
    assert "history" in schema["function"]["parameters"]["properties"]["action"]["enum"]
    for element, action in [(1,"menu"),(2,"history"),(4,"tab")]:
        assert task.resolve(dict(observation=0, element=element, action=action))
    assert task.needs_approval(dict(action="begin"))
    assert task.resolve(dict(observation=0, element=5, action="begin"))["key"] == "Edit this content (E)"
    assert len(panel(task, ("More actions","menu"), ("Version history","history"))["controls"]) == 2
    assert "menu" not in task.blocker()


def test_model_compares_multiple_routes_and_reveal_is_bounded(tmp_path):
    _, task, request = editing(tmp_path)
    certify(task, request)
    panel(task, ("Edit","begin"), ("Edit this page","begin"))
    assert task.editor_route() == (None, "") and not task.fallback()
    assert len(task.report()["controls"]) == 2
    panel(task, ("Edit","reveal"), ("More actions","menu"))
    task.panel[1]["controls"][0].update(visible=False, reveal_for=["begin"])
    assert not task.fallback()
    args = dict(action="reveal",element=1,observation=0)
    assert task.resolve(args)["key"] == "Edit"
    task.plan.explored.add(task.plan.route(task.panel[1], task.panel[1]["controls"][0], "reveal"))
    assert [c["id"] for c in task.report()["controls"]] == [2]


def test_history_is_available_without_a_route_keyword_unless_excluded(tmp_path):
    browser = Work("test", tmp_path, PAGE)
    for words, permitted in [("Open version history", True), ("Read this", True),
                             ("Read this without opening history", False)]:
        task = EdgeTask(words + " " + PAGE + "/History", BrowserPreferences(interaction="interactive"))
        task.bind(browser, lambda:browser)
        assert bool(panel(task, ("Page history","history"))["controls"]) == permitted


def test_page_menu_requires_model_selection_and_cannot_repeat(tmp_path):
    _, task, request = editing(tmp_path)
    certify(task,request)
    assert task.fallback() == INSPECT
    panel(task, ("Page actions","menu"))
    assert task.fallback() is None
    args = dict(action="menu",element=1,observation=0)
    assert task.needs_approval(args)
    assert task.resolve(args)["key"] == "Page actions"
    assert not task.fallback()
    task.plan.explored.add(task.plan.route(task.panel[1], task.panel[1]["controls"][0], "menu"))
    assert [r["id"] for r in panel(task, ("Page actions", "menu"), ("Version history","history"))["controls"]] == [2]
    panel(task, ("Edit page", "begin"))
    assert not task.fallback()


def test_search_a_context_article_ranks_results_and_scopes_links(tmp_path):
    b = Work("test",tmp_path,PAGE)
    task = EdgeTask("从团队首页找到 Release plan 这篇文章，读完给标题加个点 " + PAGE, BrowserPreferences(interaction="full"))
    assert task.should_attach(PAGE) and task.finding and task.title_only
    task.bind(b,lambda:b)
    panel(task, ("Edit", "begin"), ("Search Confluence (/)", "open_search"))
    assert task.fallback() is None and task.resolve(dict(action="open_search",observation=0,element=2))
    destination = PAGE.replace("218","220")
    task.panel[1]["links"] = [dict(title="Other",url=PAGE.replace("218",str(300+n))) for n in range(50)]
    task.panel[1]["links"].extend([dict(title="Release plan", url=destination+"?tracking=x"),
                                  dict(title="Release plan", url=PAGE.replace("example.","other."))])
    view = task.report()
    assert view["truncated"] and view["links"][0]["url"] == destination
    assert all("begin" not in c["actions"] for c in view["controls"])
    task.remember_links(PAGE,view)
    assert destination in task.targets and not any("other.invalid" in link for link in task.targets)
    assert not task.fallback()


def test_stale_article_stops_before_begin(tmp_path):
    b, task, request = editing(tmp_path)
    certify(task, request)
    panel(task, ("Edit","begin"))
    with pytest.raises(HarnessError, match="article changed"):
        asyncio.run(task.act(**act(0,"begin")[1]))
    assert not b.actions and not task.verified_page


def test_lookup_recovery_uses_only_a_requested_name_and_observed_destination(tmp_path):
    b = Work("test",tmp_path,PAGE)
    task = EdgeTask('From this team summary find the article "Release plan" ' + PAGE, BrowserPreferences())
    assert task.should_attach(PAGE)
    task.bind(b,lambda:b)
    panel(task, ("Search Confluence", "quick_search"))
    args = dict(action="quick_search",value="Release plan",observation=0,element=1)
    assert task.resolve(args) and task.needs_approval(args) and task.fallback() is None
    title = "Release plan"
    destination = PAGE.replace("218","220")
    links = task.panel[1]["links"] = [dict(title=title,url=destination),dict(title=title,url=PAGE.replace("218","221")),
                                     dict(title=title,url=PAGE.replace("Release+guide","Alias"))]
    task.remember_links(PAGE,task.report())
    assert len(task.found) == 2 and task.fallback() is None
    links.pop(1)
    assert destination in task.targets and len(task.report()["links"]) == 1
    assert task.fallback() is None


def test_editor_identity_and_title_receipt(tmp_path):
    assert editor_id(WIKI+"pages/editpage.action?pageId=218") == "218"
    assert not editor_id(WIKI+"pages/editpage.action?pageId=218&pageId=219")
    b, task, request = editing(tmp_path)
    certify(task, request)
    task.fields = {"Page title":"Guide."}
    task.panel = (task.live(), dict(notices=["Comment published"]))
    assert not task.confirm_submission(dict(url=PAGE))
    task.panel[1]["notices"] = ["Page saved"]
    assert task.confirm_submission(dict(url=PAGE))
    async def read():
        return dict(url=b.url, confluence_page=dict(title="Guide.",revision=revision))
    b.observe = read
    revision = "changed"
    assert not asyncio.run(task.verify_title())
    revision = "stable"
    b.url = PAGE.replace("example.","other.")
    assert not asyncio.run(task.verify_title())
    b.url = PAGE
    assert asyncio.run(task.verify_title())


def test_missing_body_expands_then_restarts_from_first_chunk(settings,skills,monkeypatch):
    pages = setup(settings,monkeypatch, "interactive")
    original = Work.observe
    async def hidden(self, cursor=0):
        if not self.actions:
            self.reads.append(cursor)
            return dict(url=PAGE, title="Guide", gaps=["No article body was verified. A title alone is insufficient."])
        return await original(self, cursor)
    monkeypatch.setattr(Work,"observe",hidden)
    run,reply,_ = run_chat(settings, skills, "Quick read this Confluence article "+PAGE, [
        ("computer_open",dict(url=PAGE)),("computer_observe",{}),LAST])
    assert run["status"]=="completed", reply
    assert pages[PAGE].actions==["expand"] and pages[PAGE].reads==[0,0,len(FIRST)]


def test_menu_change_requires_new_editor_evidence_and_duplicate_controls_stay_passive(tmp_path):
    _, task, request = editing(tmp_path)
    certify(task,request)
    panel(task, ("Edit","begin"), ("Page actions","menu"))
    before = task.panel[1]
    view = panel(task, ("Edit","begin"), ("Version history","history"))
    assert not task.new_entry(before)
    assert view["page_map"][1]["actions"] == ["history"] and view["authorization"]["history"] == "review"
    panel(task, ("Edit","begin"), ("Revise page","begin"))
    assert task.new_entry(before)
    view = panel(task, ("Edit","begin"), ("Edit","begin"))
    assert not view["controls"] and all(i["state"]=="ambiguous" for i in view["page_map"])
    assert "Multiple" in task.blocker()
