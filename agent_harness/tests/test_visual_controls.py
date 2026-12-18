"""Offline visual control tests. The test model never sends an image over a network."""
import asyncio
from base64 import b64decode, b64encode
import json
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_harness.config import BrowserPreferences
from agent_harness.diagnostics import _digit_png
from agent_harness.edge_button_capture import button_candidate, click_button, hide_control, masked_pixels
from agent_harness.errors import HarnessError
from agent_harness.operational_browser import OperationalBrowsers
from agent_harness.runtime.edge_task import EdgeTask
from agent_harness.tests.test_confluence_recovery import PAGE
from agent_harness.tests.test_confluence_vision import CONFIG, PNG
from agent_harness.tests.test_edge_interaction import Work, JIRA, WIKI, INSPECT, editing, certify, panel
from agent_harness.tests.test_task_recovery import run_chat


NEW = b64encode(_digit_png("238950")).decode("ascii")
SIZE = struct.unpack(">II", b64decode(PNG)[16:24])
LOCATE = {"target":"edit","id":1,"confident":True}
OK = {"verified":True}


def fixture(tmp_path, monkeypatch, answers=(LOCATE,OK)):
    b, task, request = editing(tmp_path)
    certify(task,request)
    before = {"image":PNG,"pixels":"before","width":SIZE[0],"height":SIZE[1],"tab":"A","document":"D",
              "candidates":[dict(key="icon",rect=[1,2,22,38])]}
    after = {**before,"image":NEW,"pixels":"after"}
    panel(task)
    task.panel[1]["visual_candidates"] = 1
    sent, clicks = [], []
    monkeypatch.setattr("agent_harness.runtime.edge_task.asyncio.sleep", AsyncMock())
    class Vision:
        def __init__(self, config):
            assert config.max_retries == 0
        async def complete(self,messages,schemas,emit,tools=True):
            assert not tools and not schemas
            sent.append(messages[-1]["content"])
            return {"content":json.dumps(answers[len(sent)-1])}
    task.model = CONFIG, Vision, None, lambda:None
    async def control(payload):
        if payload["action"] == "visual_capture":
            return after if clicks else before
        if payload["action"] == "inspect":
            return dict(panel_revision="changed", excerpt="New form", controls=[
                dict(id=1, key="title", actions=["fill"], label="Page title", role="textbox", visible=True)])
        clicks.append(payload)
        return {"dispatched":True}
    b.work_control = control
    b.observe = AsyncMock(return_value=dict(url=PAGE, confluence_page=dict(title="Guide", revision="stable")))
    return task, b, sent, clicks, before, after


@pytest.mark.parametrize("response,stale,expected",[
    ({"ranked_ids":[2,1]},False,[2,1]),
    ({"ranked_ids":[1]},True,[]),
    ({"ranked_ids":[3,3]},False,[]),
    ({"ranked_ids":[1,4]},False,[]),
    ({"ranked_ids":[True]},False,[]),
    ({"ranked_ids":[2],"x":50},False,[]),
    ({},False,[]),
])
def test_rank_observed_choices_without_input(tmp_path,monkeypatch,response,stale,expected):
    task,b,sent,clicks,_,_ = fixture(tmp_path,monkeypatch,[response])
    panel(task,("Filters","disclose"),("Trends","tab"),("Details","menu"))
    view = task.panel[1]
    view.update(visual_binding="binding",task_tab="tab")
    for i,row in enumerate(view["controls"]):
        row["center_pct"] = [12+25*i,10]
    view["controls"].append(dict(id=4,key="protected",label="Masked region",role="control",
                                 actions=["tab"],visible=True,center_pct=[90,10],image_masked=True))
    original = b.work_control
    async def refresh(payload):
        if payload["action"] == "inspect":
            return dict(view,panel_revision="changed" if stale else "r")
        assert payload["comparison"] is True
        return await original(payload)
    b.work_control = refresh
    row = next(r for r in task.report()["controls"] if "visual_compare" in r["actions"])
    assert row["candidates"] == [1,2,3]
    args = dict(observation=task.sequence,element=row["id"],action="visual_compare",
                value="Compare the monthly breakdown")
    assert task.preview(args)["goal"] == args["value"] and task.needs_approval(args)
    with pytest.raises(HarnessError):
        task.resolve(dict(args,x=21))
    result = asyncio.run(task.act(**args))
    comparison = result["visual_comparison"]
    assert comparison["ranked_ids"] == expected and comparison["current"] == (not stale)
    assert not comparison["input_sent"] and not clicks
    assert len(sent) == 1 and args["value"] in sent[0][0]["text"] and PNG not in json.dumps(result)
    assert result["id"] != args["observation"]
    assert ("visual_compare" in result["authorization"]) == stale
    assert task.needs_approval(dict(observation=result["id"],element=2,action="tab"))
    with pytest.raises(HarnessError):
        task.resolve(args)


def test_verified_proposal_and_no_image_leak(tmp_path, monkeypatch):
    t,b,sent,clicks,_,_ = fixture(tmp_path,monkeypatch)
    assert not t.fallback()
    _, locate = t.visual_call()
    assert locate["action"] == "visual_locate" and t.needs_approval(locate)
    assert t.preview(locate)["destination"] == "gateway.invalid"
    proposal = asyncio.run(t.act(**locate))
    assert not clicks and proposal["visual_proposal"]["box"] == [1,2,22,38]
    _, click = t.visual_call()
    assert click["action"] == "visual_click" and t.needs_approval(click)
    assert t.preview(click)["button_box"] == [1,2,22,38]
    for extra in ({"value":"Edit"},{"x":20,"y":30},{"element":3},{"observation":0}):
        with pytest.raises(HarnessError):
            t.resolve({**click,**extra})
    result = asyncio.run(t.act(**click))
    assert result["visual_verification"]["verified"] and len(clicks)==1
    assert clicks[0]["key"] == "icon" and clicks[0]["action"] == "begin" and "x" not in clicks[0]
    assert [len(parts) for parts in sent] == [2,3] and NEW in str(sent[1]) and PNG in str(sent[1])
    assert PNG not in str(proposal) and NEW not in str(result) and not t.visual
    with pytest.raises(HarnessError):
        t.resolve(click)


@pytest.mark.parametrize("bad", [{}, {"id":1}, {**LOCATE,"id":True}, {**LOCATE,"id":2},
    {**LOCATE,"confident":False}, {**LOCATE,"target":"publish"}, {**LOCATE,"x":1}, ["unexpected"]])
def test_untrusted_model_output_cannot_become_input(tmp_path, monkeypatch, bad):
    t,b,sent,clicks,_,_ = fixture(tmp_path,monkeypatch,[bad])
    with pytest.raises(HarnessError):
        asyncio.run(t.act(**t.visual_call()[1]))
    assert len(sent)==1 and not clicks and not t.visual_call() and not t.visual


@pytest.mark.parametrize("bad", ["tab","pixels","image","negative","malformed"])
def test_unverified_click_never_retries(tmp_path,monkeypatch,bad):
    answers = {"negative":{"verified":False},"malformed":{"verified":1}}
    t,b,sent,clicks,before,after = fixture(tmp_path,monkeypatch,[LOCATE,answers.get(bad,OK)])
    if bad=="tab":
        after["tab"]="B"
    elif bad in {"image","pixels"}:
        after[bad]=before[bad]
    asyncio.run(t.act(**t.visual_call()[1]))
    click = t.visual_call()[1]
    with pytest.raises(HarnessError):
        asyncio.run(t.act(**click))
    assert len(sent)==(2 if bad in answers else 1) and t.visual_unknown
    assert not t.receipt and not t.visual_call() and len(clicks)==1 and not t.fallback()
    with pytest.raises(HarnessError):
        t.resolve(click)


@pytest.mark.parametrize("pref", [dict(vision=False), dict(visual_controls=False), dict(interaction="interactive"),
                                  dict(interaction="read_only"),dict(reading="quick")])
def test_modes_cannot_authorize_visual_edit(tmp_path,monkeypatch,pref):
    t,*_ = fixture(tmp_path,monkeypatch)
    t.options = t.options.model_copy(update=pref)
    assert not t.visual_call()


def test_regular_controls_first_and_no_capture_on_text_only_or_partial(tmp_path,monkeypatch):
    t,b,sent,clicks,before,after = fixture(tmp_path,monkeypatch)
    for label,action in [("Edit page","begin"), ("Page actions","menu")]:
        panel(t,(label,action))
        t.panel[1]["visual_candidates"]=2
        assert bool(t.visual_call()) == (action == "menu")
    panel(t, ("More actions", "menu"))
    t.panel[1]["visual_candidates"]=2
    assert t.visual_call()
    t.panel[1]["controls"]=[]
    assert t.visual_call()
    t.prompt += " Use text only."
    assert not t.visual_call()
    t.prompt="Edit page"
    t.verified_page=None
    assert not t.visual_call() and not clicks and not sent


def test_manual_handoff_and_stale_article_cancel_click(tmp_path,monkeypatch):
    task,b,_,clicks,_,_ = fixture(tmp_path,monkeypatch)
    asyncio.run(task.act(**task.visual_call()[1]))
    click = task.visual_call()[1]
    b.control_epoch += 1
    with pytest.raises(HarnessError):
        task.resolve(click)
    task,b,_,clicks,_,_ = fixture(tmp_path,monkeypatch)
    asyncio.run(task.act(**task.visual_call()[1]))
    b.observe.return_value["confluence_page"]["revision"]="new"
    with pytest.raises(HarnessError,match="article changed"):
        asyncio.run(task.act(**task.visual_call()[1]))
    assert not clicks and not task.visual


def test_protected_controls_and_masking():
    for label in ("Share","Delete","API key","Sign out","Profile","Attachment","Permissions"):
        assert hide_control(50000,"button",label)
        assert hide_control(50000,"button",label,comparison=True)
    assert hide_control(50000,"button","More actions")
    assert not hide_control(50000,"button","More actions",comparison=True)
    assert hide_control(50000,"button","More actions for profile",comparison=True)
    assert hide_control(50004,"textbox","Example") and hide_control(50030,"","")
    area = (20,20,120,120)
    assert button_candidate(50000,"button",(30,30,65,61),area,[],True,False,False)
    for kind,role,box,actions,enabled in [(50000,"button",(10,10,34,34),[],True),
            (50000,"button",area,[],False),(50005,"link",area,[],True),(50000,"button",area,["submit"],True)]:
        assert not button_candidate(kind,role,box,area,actions,enabled,True,True)
    masked=masked_pixels(bytes(40000),area,[(21,21,33,33)])
    assert masked[0:4]==b"XXX\xff" and masked[-4:]==bytes(4)


@pytest.mark.parametrize("field", ["pixels","document","tab","rect"])
def test_helper_rejects_moved_or_replaced_button(field):
    proof = dict(tab="A",document="D",pixels="hash",rect=[5,6,50,60])
    capture = {**proof, "candidates":[dict(key="icon",rect=proof["rect"],bounds=proof["rect"])]}
    request = dict(key="icon",visual={**proof,field:"changed"})
    with pytest.raises(OSError):
        click_button(SimpleNamespace(),None,12,lambda:True,object(),request,capture)


@pytest.mark.parametrize("url,prompt,expected", [(JIRA, "Create a Jira issue","create"), (PAGE,"Search Confluence","search"),
    (PAGE,'Click the "Preview" button',"view"), (PAGE,'点击“预览”按钮',"view"),
    (PAGE,"Open page history","history"),(PAGE,"Expand the section","expand"),(PAGE,"Zoom in on this diagram","zoom_in")])
def test_control_goals_come_from_the_user(tmp_path,url,prompt,expected):
    b=Work("test",tmp_path,url)
    task=EdgeTask(prompt+" "+url,BrowserPreferences(interaction="full"))
    task.should_attach(url)
    task.bind(b,lambda:b)
    task.model=CONFIG,None,None,None
    panel(task)
    task.panel[1]["visual_candidates"]=3
    assert task.report()["controls"][0]["target"]==expected


@pytest.mark.parametrize("label",["Approve","Delete","Confirm","Save","Submit","Change permissions","下载","发布","编辑"])
def test_quoted_navigation_cannot_supply_mutation_goals(label):
    task = EdgeTask(f'Click the "{label}" button {PAGE}',BrowserPreferences())
    assert not task.requested_view


def test_no_click_when_post_view_model_budget_is_exhausted(tmp_path,monkeypatch):
    t,_,_,clicks,_,_=fixture(tmp_path,monkeypatch)
    asyncio.run(t.act(**t.visual_call()[1]))
    def exhausted():
        raise HarnessError("step_limit","No remaining verification step.")
    t.model=(*t.model[:2],exhausted,t.model[3])
    with pytest.raises(HarnessError,match="remaining verification"):
        asyncio.run(t.act(**t.visual_call()[1]))
    assert not clicks and not t.visual_unknown


@pytest.mark.parametrize("decline",["visual_locate","visual_click"])
def test_declined_visual_approval_stops_in_trusted_chat(settings,skills,monkeypatch,decline):
    operations=[]
    settings.models["demo"]=CONFIG.model_copy(update={"context_window":None})
    class Icons(Work):
        async def work_control(self,payload):
            operations.append(payload["action"])
            if payload["action"]=="inspect":
                return dict(url=WIKI,controls=[],excerpt="Site",panel_revision="r",visual_candidates=1)
            if payload["action"]=="visual_capture":
                return dict(image=PNG,width=SIZE[0],height=SIZE[1],tab="A",document="D",pixels="before",
                            candidates=[dict(key="icon",rect=[10,20,40,50])])
            raise AssertionError("Unexpected physical action")
    monkeypatch.setattr(OperationalBrowsers,"make_session",lambda manager,*args:Icons(*args))
    run,_,_=run_chat(settings,skills,"Search Confluence for a release article "+WIKI,[
        ("computer_open",dict(url=WIKI)),INSPECT, ("computer_act", dict(observation=1,element=1,action="visual_locate")),
        '{"target":"search","id":1,"confident":true}',
        ("computer_act", dict(observation=2,element=1,action="visual_click"))],approve=lambda a:a.get("action")!=decline)
    assert run["error"]["code"]=="approval_denied"
    assert operations==(["inspect"] if decline=="visual_locate" else ["inspect","visual_capture"])
    assert PNG not in str(run["events"])
    assert not any(e["data"]["can_allow_all"] for e in run["events"] if e["type"]=="approval_required")


@pytest.mark.parametrize("rows,region,match", [
    ([],[1,2,22,38],False),
    ([("icon",[1,2,22,38])],[3,3,21,36],True),
    ([("icon",[1,2,22,38]),("other",[0,1,21,37])],[1,2,22,38],False),
    ([("icon",[1,2,22,38])],[1,2,6,8],False),
])
def test_region_discovery_without_numbered_buttons(tmp_path,monkeypatch,rows,region,match):
    result = dict(target="edit", box=region, confident=True)
    t,b,sent,clicks,frame,_ = fixture(tmp_path,monkeypatch,[result,OK])
    t.panel[1].update(visual_candidates=0,visual_discovery=True,visual_binding="bound",task_tab="A")
    frame["candidates"] = [dict(key=key,rect=rect,anchor=True) for key,rect in rows]
    report = asyncio.run(t.act(**t.visual_call()[1]))
    assert len(sent) == 1 and "incomplete" in sent[0][0]["text"] and not clicks
    assert not t.fallback() and PNG not in str(report)
    if match:
        assert report["visual_proposal"]["box"] == [1,2,22,38]
        assert t.visual and t.needs_approval(t.visual_call()[1])
        asyncio.run(t.act(**t.visual_call()[1]))
        assert len(clicks)==1 and clicks[0]["key"]=="icon" and "box" not in clicks[0]
    else:
        assert not t.visual_call() and not report["visual_observation"]["matched"]


def test_passive_landmarks_are_redacted_and_anchors_stay_local():
    from agent_harness.edge_actions import icon_anchor, landmark
    assert not landmark("private@example.invalid", False) and not landmark("Profile", True)
    assert landmark("Share", True) == "Share" and landmark("Copy link", True) == "Copy link"
    assert icon_anchor(PAGE,PAGE+"#","","")
    for link in (PAGE+"/history", PAGE+"#other", "https://other.invalid/", ""):
        assert not icon_anchor(PAGE,link,"","")
    assert not icon_anchor(PAGE,PAGE+"#","More actions","")
