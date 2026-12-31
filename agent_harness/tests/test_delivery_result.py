"""Claims must be supported by current evidence, independent of the reply channel."""
import asyncio
import json
import os
import sys

import pytest

from agent_harness.tests.test_feature_delivery import NEW, FIXED, PROMPT, prepare, run, verdict, write
from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_task_recovery import run_chat


QUESTIONS = ["请修改 launch.py，让 Python 起不来时也能看到失败原因。",
             "请在 launch.py 实现启动诊断功能，让 Python 起不来时也能看到失败原因。"]
SOURCE = "Ref,Region,State,Value\nK11,East,Ready,18\nK12,West,Hold,19\nK13,North,Ready,37\n"
PROMPT_CSV = "Export from orders.csv to result.csv with columns Ref,Value where State = Ready."
WRONG = "Ref,Value\nK11,18\nK12,19\nK13,37\n"
RIGHT = WRONG.replace("K12,19\n", "")


def read(path):
    return "read_file", {"path":path}


@pytest.mark.parametrize("question", QUESTIONS)
def test_ineffective_change_never_completes(settings, skills, question):
    result, reply, _ = run_chat(settings, skills, question, [
        ("write_file", {"path":"launch.py","content":"def probe(): return 'Python is running'"}), "Done."])
    assert result["status"] == "blocked" and not (settings.workspace / "launch.py").exists()
    assert any(e["data"].get("error", {}).get("code") == "feature_plan_invalid"
               for e in result["events"] if e["type"] == "tool_result")


def test_indirect_change_retained_not_delivered(settings, skills):
    (settings.workspace / "mutate.py").write_text("open('launch.py','w').write('print(1)')")
    result, reply, _ = run_chat(settings, skills, QUESTIONS[0], [
        ("run_command", {"argv":[sys.executable,"mutate.py"]}), "Done."])
    assert result["status"] == "blocked" and "Unplanned executable" in reply and "launch.py" in reply
    assert (settings.workspace / "launch.py").exists()
    result, reply, _ = run_chat(settings, skills, "Explain launch.py without changing it.",
                                [read("launch.py"), "It prints one."])
    assert result["status"] == "completed" and "Ready for" not in reply


@pytest.mark.skipif(os.name != "nt", reason="Windows command entry point")
@pytest.mark.parametrize("question", QUESTIONS)
def test_amend_after_wrong_assumption_and_recheck_original(settings, skills, question, monkeypatch):
    old = "print('workbench')\n"
    root = settings.workspace
    (root / "launch.py").write_bytes(old.encode())
    launcher = '@echo off\n"%TRIAL_PYTHON%" launch.py\n'
    (root / "open.cmd").write_bytes(launcher.encode())
    monkeypatch.setenv("FIXTURE_PYTHON", sys.executable)
    (root / "healthy.cmd").write_text('@echo off\nset "TRIAL_PYTHON=%FIXTURE_PYTHON%"\ncall open.cmd\n')
    (root / "absent.cmd").write_text(
        '@echo off\nset "TRIAL_PYTHON=%CD%\\missing.exe"\nset "TRIAL_REPORT=.harness\\attempt-%RANDOM%.txt"\n'
        'if not exist .harness mkdir .harness\ncall open.cmd\nif not errorlevel 1 exit /b 3\n'
        'if not exist "%TRIAL_REPORT%" exit /b 4\ntype "%TRIAL_REPORT%"\n')
    base = {"behavior":"Healthy start","argv":["cmd.exe","/d","/c","healthy.cmd"],"expected":"workbench"}
    case = {"behavior":"Start without the interpreter","argv":["cmd.exe","/d","/c","absent.cmd"],
            "expected":"Python missing"}
    plan = dict(owner="launch.py", targets=["launch.py"], impact="shared", protected=[base], scenario=case,
                reason="Assumed the workbench could show diagnostics.")
    change = old + "def status(): return 'Python is running'\n"
    fixed = ('@echo off\nif not exist "%TRIAL_PYTHON%" (\n  echo Python missing>"%TRIAL_REPORT%"\n'
             '  exit /b 1\n)\n"%TRIAL_PYTHON%" launch.py\n')
    packets = []

    def revise(messages):
        receipt = json.loads(messages[-1]["content"])["receipt"]
        return "plan_feature", {**plan, "owner":"open.cmd","targets":["launch.py","open.cmd"],
                               "reason":"The outer entry point runs before Python.",
                               "amendment":{"receipt":receipt,"failed_assumption":"The app cannot start without Python."}}

    result, reply, calls = run_chat(settings, skills, question, [
        read("launch.py"), ("plan_feature", plan), run(base), write(change,old,"launch.py"),
        run(case), "Done.", read("open.cmd"), revise, write(fixed,launcher,"open.cmd"),
        run(case), run(base), "Ready.", verdict(packets)])
    assert result["status"] == "completed", (result["error"],reply)
    assert any(e["data"].get("result", {}).get("exit_code") == 4 for e in result["events"]
               if e["type"] == "tool_result" and e["data"].get("ok"))
    assert len(packets) == 1 and packets[0]["amendments"]
    assert packets[0]["observations"][0]["actual"] == "Python missing"
    assert packets[0]["observations"][1]["baseline"]["actual"] == "workbench"
    assert "Ready for user testing" in reply


@pytest.mark.parametrize("explicit", [False,True])
def test_export_reject_wrong_file_then_wrong_rows_then_accept(settings, skills, explicit):
    root = settings.workspace
    (root / "orders.csv").write_bytes(SOURCE.encode())
    (root / "other.csv").write_bytes(RIGHT.encode())
    def report(messages):
        ref = json.loads(messages[-1]["content"])["receipt"]
        return "report_task_outcome", {"status":"completed","evidence":[
            {"criterion":1,"receipt":ref,"observation":"Verified 2 rows in result.csv."}]}
    claim = report if explicit else "Exported 2 matching rows."
    steps = [("report_task_outcome", {"status":"working","goal":PROMPT_CSV,
              "criteria":["Verify the selected rows and columns."]})] if explicit else []
    steps.extend([read("orders.csv"), read("other.csv"), claim, write(WRONG,"","result.csv"),
                  read("result.csv"), claim, write(RIGHT,WRONG,"result.csv"), read("result.csv"), claim])
    # The write helper uses SHA256 of an existing file. Use the new-file contract for creation.
    steps[-6][1]["expected_sha256"] = ""
    if explicit:
        steps.append("Exported 2 matching rows.")
    result, reply, calls = run_chat(settings, skills, PROMPT_CSV, steps)
    assert result["status"] == "completed", (result["error"], reply)
    assert any("Reopen result.csv" in c for c in calls)
    assert any("Expected 2 rows" in c and "found 3" in c for c in calls)
    assert (root / "result.csv").read_bytes() == RIGHT.encode()
    assert sum(e["type"] == "task_outcome" and e["data"]["status"] == "completed"
               for e in result["events"]) == int(explicit)


def test_compare_requested_fields_and_reject_unobserved_cause(settings, skills):
    (settings.workspace / "orders.csv").write_text(SOURCE)
    (settings.workspace / "other.csv").write_text(SOURCE)
    question = "Compare K11 and K13 in orders.csv for Value."
    answer = "K11 has 18. K13 has 37."
    result, reply, calls = run_chat(settings, skills, question, [
        read("other.csv"), answer, read("orders.csv"), answer + " This is due to a pricing change.",
        read("orders.csv"), answer])
    assert result["status"] == "completed" and reply == answer
    assert "Reopen orders.csv" in calls[2] and "unsupported cause" in calls[4]


@pytest.mark.parametrize("change", ["criteria", "interpretation"])
def test_stale_contract_does_not_reuse_verdict(settings, skills, change):
    packets = []
    finding = "Missing a required example."
    judges = iter([verdict(packets), verdict(packets, False, finding)])
    work = {"status": "working", "goal": PROMPT, "criteria": ["Modify cli.py."]}
    revised = ({**work, "criteria": [*work["criteria"], "Verify the new option."]} if change == "criteria"
               else {**work, "goal": PROMPT + " Show a usage example."})
    steps = iter([("report_task_outcome", work), *prepare(settings), write(FIXED), run(NEW)])
    answer = "Changed cli.py. NEW observed."

    async def model(messages, names, config):
        if not names:
            return {"role": "assistant", "content": next(judges)(messages)}
        if step := next(steps, None):
            return tool(step[0], **step[1])
        if len(packets) == 2:
            return {"role": "assistant", "content": answer}
        receipts = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        evidence = [{"criterion": 1, "receipt": receipts[3]["receipt"], "observation": "Changed cli.py."}]
        if packets and change == "criteria":
            evidence.append({"criterion": 2, "receipt": receipts[4]["receipt"], "observation": "NEW observed."})
        report = tool("report_task_outcome", status="completed", evidence=evidence, answer=answer)
        if not packets:
            # An approved report ends the turn after this native tool batch.
            report["tool_calls"].extend(tool("report_task_outcome", **revised)["tool_calls"])
        return report

    async def check():
        manager = make_manager(settings, skills, model)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            rid = manager.start(sid, PROMPT)
            await manager.tasks[rid]
            return manager.run(rid), manager.store.session(sid)["messages"][-1]["content"]
        finally:
            await manager.close()

    result, reply = asyncio.run(check())
    assert len(packets) == 2 and packets[0]["contract"] != packets[1]["contract"]
    assert packets[0]["revision"] == packets[1]["revision"]
    assert [p["criteria"] for p in packets] == [work["criteria"], revised["criteria"]]
    assert [p["interpretation"] for p in packets] == [work["goal"], revised["goal"]]
    assert packets[0]["proposed_answer"] == packets[1]["proposed_answer"] == answer
    if change == "interpretation":
        assert packets[0]["citations"] == packets[1]["citations"]
    assert [e["data"]["approved"] for e in result["events"] if e["type"] == "feature_review"] == [True, False]
    assert result["status"] == "blocked" and "Ready for" not in reply
    assert finding in reply


def test_answer_once_then_inaccessible_destination(settings, skills):
    (settings.workspace / "orders.csv").write_text(SOURCE)
    deny = {"path":".harness/result.csv","content":RIGHT}
    actions = iter([tool("read_file",path="orders.csv"),tool("ask_user",question="Which rows should I select?"),
                    tool("write_file",**deny),tool("write_file",**deny),{"role":"assistant","content":"Blocked."}])
    async def reply(*args):
        return next(actions,{"role":"assistant","content":"Blocked."})
    async def check():
        manager = make_manager(settings,skills,reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            first = manager.start(sid,"Export from orders.csv to .harness/result.csv with columns Ref,Value.")
            await manager.tasks[first]
            assert manager.run(first)["status"] == "needs_input"
            second = manager.start(sid,"Only State = Ready.",answer_to=first)
            await manager.tasks[second]
            result = manager.run(second)
            assert result["status"] == "blocked"
            assert sum(e["type"] == "tool_started" for e in result["events"]) == 1
            assert not manager.pending_input(manager.store.session(sid))
        finally:
            await manager.close()
    asyncio.run(check())


@pytest.mark.parametrize("mode", ["native", "json"])
def test_wrong_values_and_changed_bytes(settings,skills,mode):
    path = settings.workspace / "orders.csv"
    path.write_bytes(SOURCE.encode())
    def external_change(messages):
        path.write_bytes(SOURCE.replace("37","75").encode())
        return "K11 has 18. K13 has 37."
    result, reply, calls = run_chat(settings,skills,"Compare K11 and K13 in orders.csv for Value.", [
        read("orders.csv"), "K11 has 37 and K13 has 18.", read("orders.csv"), external_change,
        read("orders.csv"), "K11 has 18. K13 has 75."],mode=mode)
    assert result["status"] == "completed" and "75" in reply
    assert "observed Value" in calls[2] and "stale" in calls[4]


def test_amendment_cannot_remove_a_protected_case(settings,skills):
    from agent_harness.tests.test_feature_delivery import EXISTING
    steps = prepare(settings,[EXISTING])
    def invalid(messages):
        ref = json.loads(messages[-1]["content"])["receipt"]
        return "plan_feature",{**steps[-1][1],"impact":"isolated","protected":[],
                           "amendment":{"receipt":ref,"failed_assumption":"I no longer need the old behavior."}}
    result, reply, _ = run_chat(settings,skills,PROMPT,[
        *steps,run(EXISTING),write(FIXED),read("cli.py"),invalid,run(NEW),"Done."])
    assert result["status"] == "blocked" and "Ready for" not in reply
    plans = [e["data"] for e in result["events"] if e["type"] == "tool_result" and e["data"]["name"] == "plan_feature"]
    original, rejected = plans
    assert original["ok"] and original["result"]["before_edit"] == [EXISTING]
    assert not rejected["ok"] and rejected["error"]["code"] == "feature_plan_invalid"
    assert rejected["error"]["stage"] == "feature"
    assert EXISTING["behavior"] in reply and EXISTING["expected"] in reply


def test_standalone_output_is_limited_to_new_simple_scripts():
    from agent_harness.runtime.feature_delivery import structural

    request = "Write a Python script to calculate the total and run it."
    example = "print((3 + 4) * 8)"
    assert structural(request, "total.py", example)
    assert not structural(request, "total.py", example, "")
    assert not structural(request, "app/total.py", example)
    assert not structural(request, "total.py", "print(open('local.txt').read())")
    assert not structural("Create a Python launcher", "main.py", example)
    assert not structural("Modify the existing script", "main.py", example)
