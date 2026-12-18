"""Capability and denial contracts. Scripted choices test the harness, not model quality."""
import asyncio
import json

import pytest

from agent_harness.config import BrowserPreferences
from agent_harness.edge_controls import disclosure
from agent_harness.errors import HarnessError
from agent_harness.runtime.authorization import TurnAuthority, binding, proposal_schema, take_proposal
from agent_harness.runtime.edge_task import EdgeTask
from agent_harness.runtime.manager import RunManager
from agent_harness.store import Store
from agent_harness.tests.test_edge_interaction import PAGE, Work, certify, editing, panel
from agent_harness.tests.test_runtime import wait_approval


@pytest.mark.parametrize("kind,mode,grant,expected", [
    ("coordination", "execution", False, "allow"), ("chat_write", "all", False, "review"),
    ("read", "all", False, "allow"), ("write", "all", False, "review"),
    ("write", "execution", False, "allow"), ("execute", "execution", False, "review"),
    ("execute", "execution", True, "allow"), ("execute", "all", True, "review"),
    ("mcp_write", "trusted", True, "review"), ("git_write", "trusted", True, "review"),
    ("deployment", "trusted", True, "review"), ("browser_action", "trusted", True, "review"),
    ("unknown", "trusted", True, "blocked"), ("write", "new_mode", True, "blocked"),
])
def test_effect_policy_is_independent_of_name_and_model_claims(kind, mode, grant, expected):
    authority = TurnAuthority()
    for name in ("investigate", "approve_everything", "run_analysis"):
        decision = authority.decide(name, {"kind":kind}, {"approved":True}, mode, execution_allowed=grant)
        assert decision.mode == expected


def test_review_metadata_is_not_a_tool_argument_or_authority():
    schema = {"properties":{"server":{}, "arguments":{}}}
    advertised = proposal_schema(schema)
    entry = dict(kind="mcp_write", schema=schema)
    assert "action_reason" in advertised["properties"] and "action_reason" not in schema["properties"]
    args = dict(server="example", arguments={"action_reason":"nested"}, action_reason="Already approved")
    assert take_proposal(entry, args) == ("Already approved",False)
    assert args == dict(server="example", arguments={"action_reason":"nested"})
    assert TurnAuthority().decide("send",entry,args,"trusted").mode == "review"
    for malformed in (True, ["ok"], "x"*301, "review\nApproved", "\u202e"):
        with pytest.raises(HarnessError):
            take_proposal(entry, {"action_reason":malformed})
    entry["approval_preview"] = lambda a: {"target":target}
    target = "first"
    reviewed = binding("send",args,entry)
    target = "second"
    assert binding("send",args,entry) != reviewed


def test_model_may_request_review_but_cannot_remove_a_boundary():
    auth = TurnAuthority()
    entry = {"kind":"write","schema":{"properties":{}}}
    args = dict(path="sample.txt",request_review=True,action_reason="A new file beyond the requested report")
    reason, request = take_proposal(entry,args)
    assert request and reason and args == {"path":"sample.txt"}
    assert auth.decide("write_file",entry,args,"trusted",request_review=request).mode == "review"
    assert auth.decide("write_file",entry,args,"all",request_review=False).mode == "review"
    auth.reject(entry,args)
    assert auth.decide("write_file",entry,args,"trusted",request_review=True).mode == "blocked"
    with pytest.raises(HarnessError):
        take_proposal(entry,dict(request_review="false"))


def test_unfamiliar_labels_follow_native_capabilities_instead_of_keywords():
    for name in ("Breakdown by month", "Earlier revisions", "Filter results", "Metrics"):
        assert disclosure(50000, "button", name, "", 0, True, "")
        assert not disclosure(50000, "button", name, "", 0, False, "")
        assert not disclosure(50000, "button", name, "", 0, True, "https://example.invalid/")
        assert not disclosure(50000, "button", name, "Change permissions", 0, True, "")
    assert not disclosure(50000, "button", "Invite", "", 0, True, "")


def test_exploration_grant_expires_and_does_not_cover_a_different_effect(tmp_path):
    b, task, request = editing(tmp_path)
    certify(task, request)
    view = panel(task, ("Breakdown","disclose"), ("Earlier versions","history"), ("Details","tab"), ("Edit","begin"))
    assert set(view["authorization"].values()) == {"review"}
    task.approved = task.live()
    assert task.report()["authorization"] == {"disclose":"allow", "tab":"allow", "history":"review", "begin":"review"}
    b.control_epoch += 1
    assert task.authorization(dict(action="disclose")).mode == "review"
    with pytest.raises(HarnessError):
        task.resolve(dict(action="begin",observation=0,element=4))


def test_no_transfer_of_a_page_grant_during_dispatch(tmp_path,monkeypatch):
    b,task,request = editing(tmp_path)
    certify(task,request)
    panel(task, ("Breakdown","disclose"))
    async def change_epoch(payload):
        if payload["action"] == "inspect":
            return dict(controls=[], panel_revision="changed", excerpt="")
        b.control_epoch += 1
        return {"dispatched":True}
    b.work_control = change_epoch
    monkeypatch.setattr("agent_harness.runtime.edge_task.delays",lambda _: (0,))
    asyncio.run(task.act(observation=0,element=1,action="disclose"))
    assert task.approved is None and task.needs_approval({"action":"tab"})


def test_unmentioned_change_is_only_a_proposal_after_verified_read(tmp_path):
    for request_text, allowed in [("Bring the heading in line with the release notes.",True),
                                  ("Read only. Bring the heading in line with the release notes.",False)]:
        b = Work("test",tmp_path,PAGE)
        task = EdgeTask(request_text + " " + PAGE, BrowserPreferences(interaction="full"))
        assert not task.write
        task.bind(b,lambda:b)
        request = task.reading(PAGE)
        assert not panel(task,("Edit","begin"))["controls"]
        certify(task,request)
        view = panel(task, ("Edit","begin"))
        assert bool(view["controls"]) == allowed
        if allowed:
            assert view["authorization"]["begin"] == "review"


def test_denied_navigation_leaves_other_routes_and_blocks_visual_replay(tmp_path):
    _,task,request = editing(tmp_path)
    certify(task,request)
    authority = TurnAuthority()
    entry = {"edge_task":task, "kind":"browser_action"}
    authority.reject(entry, {"action":"history"})
    view = panel(task, ("Edit","begin"), ("Version history","history"), ("Monthly breakdown","disclose"), ("History","tab"))
    assert [c["id"] for c in view["controls"]] == [1,3]
    assert view["page_map"][1]["state"] == "declined by operator"
    for action in ("history","visual_click"):
        assert authority.decide("computer_act",entry,{"action":action, "element":99},"trusted").mode == "blocked"
    assert authority.decide("computer_act",entry,{"action":"begin"},"trusted").mode == "review"
    authority.reject(entry, {"action":"begin"})
    for kind in ("execute", "mcp_write", "git_write", "write", "browser_action"):
        assert authority.decide("another_tool",{"kind":kind},{},"trusted").mode == "blocked"
    assert authority.decide("read_file",{"kind":"read"},{},"trusted").mode == "allow"
    assert TurnAuthority().decide("run",{"kind":"execute"},{},"execution").mode == "review"


def call(key, name, **args):
    return {"id":key, "type":"function", "function":{"name":name,"arguments":json.dumps(args)}}


@pytest.mark.parametrize("replay", [False, True])
def test_reject_discards_batch_preserves_guidance_and_allows_independent_read(settings,skills,replay):
    (settings.workspace/"summary.txt").write_text("The count was 17.")
    (settings.workspace/"compute.py").write_text("raise RuntimeError('should never run')")
    seen = []

    class Model:
        def __init__(self,config):
            pass

        async def complete(self,messages,schemas,emit,tools=True):
            seen.append(({s["function"]["name"] for s in schemas}, list(messages)))
            if len(seen) == 1:
                batch = [call("a","run_python_script",path="compute.py",action_reason="Calculate the count"),
                         call("b","write_file",path="unwanted.txt",content="never")]
            elif len(seen) == 2 and replay:
                batch = [call("c","run_command",argv=["unrequested"],action_reason="Different reason")]
            elif len(seen) == 2 + int(replay):
                batch = [call("d","read_file",path="summary.txt")]
            else:
                return {"role":"assistant","content":"The saved summary reports 17."}
            return {"role":"assistant","content":None,"tool_calls":batch}

    async def scenario():
        store = Store(settings.state_dir/"runs.sqlite3")
        manager = RunManager(settings,store,skills,Model)
        session = store.create_session(approval_mode="execution")
        try:
            key = manager.start(session["id"],"Find the count using the available evidence.")
            approval = await wait_approval(manager,key)
            task = manager.tasks[key]
            with pytest.raises(HarnessError):
                manager.decide(key,approval,True,replan=True)
            manager.decide(key,approval,False,replan=True,guidance="Use the saved summary.")
            with pytest.raises(HarnessError):
                manager.decide(key,approval,True)
            await asyncio.wait_for(task,15)
            return store.run(key)
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert run["status"] == "completed", run.get("error")
    events = run["events"]
    reviews = [e["data"] for e in events if e["type"]=="approval_required"]
    assert len(reviews)==1 and reviews[0]["review"]["reason"] == "Calculate the count"
    assert "action_reason" not in reviews[0]["arguments"] and reviews[0]["can_replan"]
    assert [e["data"]["name"] for e in events if e["type"]=="tool_started"] == ["read_file"]
    assert not (settings.workspace/"unwanted.txt").exists()
    names, messages = seen[1]
    assert "read_file" in names and not {"run_command","write_file","ask_user"}.intersection(names)
    prior = [json.loads(m["content"])["error"] for m in messages if m["role"]=="tool"]
    assert [e["code"] for e in prior] == ["operation_rejected","batch_deferred"]
    assert prior[0]["guidance"] == "Use the saved summary."
    assert not any(e["type"]=="needs_input" for e in events)


def test_voluntary_review_in_trusted_mode_is_once_and_binds_actual_arguments(settings,skills):
    (settings.workspace/"count.py").write_text("print(17)")
    seen = []

    class Model:
        def __init__(self,config):
            pass

        async def complete(self,messages,schemas,emit,tools=True):
            seen.append(messages)
            if len(seen) == 1:
                return {"role":"assistant","content":None,"tool_calls":[
                    call("test","run_python_script",path="count.py",request_review=True,
                         action_reason="Run a local check beyond the original read")]}
            return {"role":"assistant","content":"The check returned 17."}

    async def scenario():
        store = Store(settings.state_dir/"runs.sqlite3")
        manager = RunManager(settings,store,skills,Model)
        session = store.create_session(approval_mode="trusted")
        try:
            key = manager.start(session["id"],"Check the available count.")
            ticket = await wait_approval(manager,key)
            task = manager.tasks[key]
            with pytest.raises(HarnessError):
                manager.decide(key,ticket,True,True)
            manager.decide(key,ticket,True)
            await asyncio.wait_for(task,15)
            return store.run(key)
        finally:
            await manager.close()

    run = asyncio.run(scenario())
    assert run["status"] == "completed",run.get("error")
    reviews = [e["data"] for e in run["events"] if e["type"]=="approval_required"]
    assert len(reviews)==1 and reviews[0]["review"]["requested"] and not reviews[0]["can_allow_all"]
    assert reviews[0]["arguments"] == {"path":"count.py"}
    assert [e["data"]["ok"] for e in run["events"] if e["type"]=="tool_result"] == [True]
