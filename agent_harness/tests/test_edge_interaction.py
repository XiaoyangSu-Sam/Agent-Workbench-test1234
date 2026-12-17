"""Scripted ordinary chat and live-reference tests for work Edge. No accounts or networks."""
import asyncio
import pytest

from agent_harness.config import BrowserPreferences
from agent_harness.edge_controls import classify, portal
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
