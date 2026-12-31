"""Scripted model, real conversations, workspace receipts and local processes."""
import asyncio
import hashlib
import json
import sys

import pytest

from agent_harness.tests.test_goals import make_manager, tool
from agent_harness.tests.test_task_recovery import run_chat

TASK = "Implement the backend launch diagnostic and run its regression test."
DENIED = ("write_file", {"path": ".harness/launch.py", "content": "diagnostic = True\n"})
NOTE = ("read_file", {"path": "note.txt"})
QUESTION = "Which development folder should I use?"
CHECKLIST = """The diagnostic checks the following.
1. **Executable exists** — is the configured Python path a real file?
2. **Executable flag** — is it executable by the current user?

### Backend
- Added POST /api/diagnostics/python
All 36 existing model tests pass."""
WRITE = ("write_file", {"path": "launch.py", "content": "diagnostic = True\n"})
WORK = ("report_task_outcome", {"status": "working", "goal": TASK, "criteria": [
    "Modify the candidate source to add the requested diagnostic.",
    "Run the launch-failure test against that change.",
]})


def claim(*indices):
    def report(messages):
        receipts = [json.loads(m["content"])["receipt"] for m in messages if m["role"] == "tool"
                    and "receipt" in json.loads(m["content"])]
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": n, "receipt": receipts[i], "observation": text}
            for n, (i, text) in enumerate(zip(indices, ["I added diagnostics.", "I tested the changes."]), 1)
        ]}
    return report


def skill_prompt(settings, skills, prefix):
    (settings.workspace / "note.txt").write_text("Unrelated note")
    if prefix:
        folder = settings.root / "skills/clarify-intent"
        folder.mkdir()
        (folder / "SKILL.md").write_text("---\nname: clarify-intent\ndescription: Clarify intent\n---\nAsk only if needed.")
        skills.refresh()
    return prefix + TASK


@pytest.mark.parametrize("prefix", ["", "/clarify-intent "])
@pytest.mark.parametrize("steps", [
    [WORK, DENIED, NOTE, claim(-1, -1), "Done."],
    [DENIED, CHECKLIST],
    [DENIED, "I implemented the diagnostic."],
    [WORK, NOTE, claim(-1, -1), "Done."],
    [NOTE, CHECKLIST],
    [WRITE, DENIED, CHECKLIST],
])
def test_reject_unverified_delivery(settings, skills, prefix, steps):
    run, reply, _ = run_chat(settings, skills, skill_prompt(settings, skills, prefix), steps)
    assert run["status"] == "blocked", (run["status"], reply)
    assert not any(e["type"] == "input_requested" or
                   (e["type"] == "task_outcome" and e["data"]["status"] == "completed") for e in run["events"])
    assert "36" not in reply
    if DENIED in steps:
        assert ".harness/launch.py" in reply and "workspace" in reply.lower()
    if WRITE in steps:
        assert (settings.workspace / "launch.py").is_file() and "launch.py" in reply
        assert "retained" in reply.lower()


@pytest.mark.parametrize("prefix", ["", "/clarify-intent "])
def test_real_question_and_single_resume(settings, skills, prefix):
    prompt = skill_prompt(settings, skills, prefix).replace(" and run its regression test", "")
    actions = iter([tool("write_file", **DENIED[1]), {"role": "assistant", "content": QUESTION},
                    tool("ask_user", question=QUESTION),
                    tool("write_file", path="dev/launch.py", content="diagnostic = True\n"),
                    {"role": "assistant", "content": "Implemented in dev/launch.py."}])

    async def reply(messages, names, config):
        return next(actions)

    async def scenario():
        manager = make_manager(settings, skills, reply)
        try:
            sid = manager.create_session(approval_mode="trusted")["id"]
            first = manager.start(sid, prompt)
            await manager.tasks[first]
            assert manager.run(first)["status"] == "needs_input"
            assert manager.pending_input(manager.store.session(sid))["question"] == QUESTION
            second = manager.start(sid, "Use dev/launch.py.", answer_to=first)
            await manager.tasks[second]
            run = manager.run(second)
            assert run["status"] == "completed", run["error"]
            assert [e["data"]["name"] for e in run["events"] if e["type"] == "tool_started"] == ["write_file"]
            assert not manager.pending_input(manager.store.session(sid))
            assert (settings.workspace / "dev/launch.py").read_text() == "diagnostic = True\n"
        finally:
            await manager.close()

    asyncio.run(scenario())


def test_read_only_checklist_is_a_report(settings, skills):
    (settings.workspace / "note.txt").write_text(CHECKLIST)
    run, reply, _ = run_chat(settings, skills, "Read note.txt and quote the diagnostic checklist.", [NOTE, CHECKLIST])
    assert run["status"] == "completed" and reply == CHECKLIST


def test_recover_authorized_write_and_bound_failed_retries(settings, skills):
    other = ("write_file", {**DENIED[1], "content": "another attempt"})
    run, reply, _ = run_chat(settings, skills, "Implement the launch diagnostic in launch.py.",
                             [DENIED, other, WRITE, "Implemented in launch.py."])
    assert run["status"] == "completed", reply
    assert len([e for e in run["events"] if e["type"] == "tool_started"]) == 2
    assert any(e["type"] == "task_recovery_result" and e["data"]["status"] == "recovered" for e in run["events"])
    assert not (settings.workspace / DENIED[1]["path"]).exists()


def test_wrong_output_and_unchanged_dirty_file_do_not_count(settings, skills):
    target = settings.workspace / "launch.py"
    target.write_bytes(b"dirty = True\n")
    unchanged = ("write_file", {"path": target.name, "content": target.read_text(),
                                "expected_sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
    run, reply, _ = run_chat(settings, skills, "Implement a diagnostic in launch.py.",
                             [unchanged, ("write_file", {"path": "unrelated.py", "content": "x=1"}), "Done."])
    assert run["status"] == "blocked", reply
    assert target.read_bytes() == b"dirty = True\n"


def pytest_call(name):
    return "run_command", {"argv": [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", name]}


@pytest.mark.parametrize("case", ["current", "unrelated", "old", "reverted", "fake", "wrong_receipt"])
def test_candidate_bound_test_evidence(settings, skills, case):
    path = settings.workspace / "launch.py"
    path.write_bytes(b"dirty = 1\n")
    (settings.workspace / "test_launch.py").write_text("import launch\ndef test_diagnostic(): assert launch.diagnostic\n")
    (settings.workspace / "test_model.py").write_text("def test_model(): assert True\n")
    write = ("write_file", {"path": "launch.py", "content": "dirty = 1\ndiagnostic = True\n",
                            "expected_sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    check = pytest_call("test_model.py" if case == "unrelated" else "test_launch.py")
    if case == "fake":
        check = ("run_command", {"argv": [sys.executable, "-c", "print('1 passed')"]})
    steps = [WORK, write, check]
    if case in {"old", "reverted"}:
        steps.append(("write_file", {"path": "launch.py", "content": "dirty = 1\n" if case == "reverted"
                                     else "dirty = 1\ndiagnostic = False\n",
                                     "expected_sha256": hashlib.sha256(write[1]["content"].encode()).hexdigest()}))
    steps.extend([claim(0, 0 if case == "wrong_receipt" else 1), "I added diagnostics and tested them."])
    run, reply, _ = run_chat(settings, skills, TASK, steps)
    assert run["status"] == ("completed" if case == "current" else "blocked"), reply
    if case != "current":
        assert not any(e["type"] == "task_outcome" and e["data"]["status"] == "completed" for e in run["events"])


@pytest.mark.parametrize("mode", ["native", "json"])
def test_implicit_completion_cannot_substitute_an_unrelated_edit(settings, skills, mode):
    run, reply, _ = run_chat(settings, skills, "Add function diagnose to launch.py.",
                             [WRITE, "I added the function."], mode=mode)
    assert run["status"] == "blocked" and "diagnose" in reply


def test_dirty_target_recovered_with_fresh_hash_and_matching_readback(settings, skills):
    path = settings.workspace / "launch.py"
    path.write_bytes(b"# unsaved local work\n")
    prompt = "Add function diagnose to launch.py."
    plan = ("report_task_outcome", {"status": "working", "goal": prompt, "targets": ["launch.py"],
                                    "criteria": ["Add the function to launch.py."]})
    def repair(messages):
        read = json.loads(messages[-1]["content"])["result"]
        return "edit_file", {"path": path.name, "expected_sha256": read["sha256"],
                             "old_text": read["content"], "new_text": read["content"] + "\ndef diagnose(): return 42"}
    run, reply, _ = run_chat(settings, skills, prompt, [
        plan, WRITE, ("read_file", {"path": path.name}), repair, ("read_file", {"path": path.name}),
        claim(-1), "Implemented the function in launch.py.",
    ])
    assert run["status"] == "completed", reply
    assert path.read_text() == "# unsaved local work\ndef diagnose(): return 42\n"
    assert any(e["type"] == "task_recovery_result" and e["data"]["status"] == "recovered" for e in run["events"])


def test_inflated_test_count_after_real_run_is_rejected(settings, skills):
    (settings.workspace / "test_launch.py").write_text("import launch\ndef test_value(): assert launch.diagnostic\n")
    run, reply, _ = run_chat(settings, skills, TASK,
                             [WRITE, pytest_call("test_launch.py"), "All 36 existing model tests pass."])
    assert run["status"] == "blocked" and "36" not in reply


@pytest.mark.parametrize("text, counts", [
    ("The command exited 0 with 7 tests passed.", ["7"]),
    ("Status 0 and 23 existing unit tests have passed.", ["23"]),
    ("19 tests passed, 1 skipped. Exit 0.", ["19"]),
    ("0 errors, 8 passed.", ["8"]),
    ("0 failures\n3 regression tests passed", ["3"]),
    ("7 tests pass, 11 other tests pass.", ["7", "11"]),
    ("The result is 5 of 7 tests passed.", ["5"]),
    ("6/7 tests passed.", ["6"]),
    ("It exited 0 and 1,203 end-to-end tests passed.", ["1,203"]),
    ("Exit 0, 0 failed, 3 test files.", []),
])
def test_pass_counts_belong_to_the_test_phrase(text, counts):
    from agent_harness.runtime.coding_evidence import COUNT
    assert COUNT.findall(text) == counts


@pytest.mark.parametrize("reported", [7, 8, 0, "6/7"])
def test_report_with_exit_status_and_test_count(settings, skills, reported):
    (settings.workspace / "test_launch.py").write_text(
        "import launch\nimport unittest\nclass Launch(unittest.TestCase):\n" + "".join(
            f"    def test_path_{i}(self): self.assertTrue(launch.diagnostic)\n" for i in range(7)))
    command = ("run_command", {"argv": [sys.executable, "-B", "-m", "unittest", "test_launch.py"]})
    text = f"The command exited 0 with {reported} tests passed."

    def report(messages):
        name, args = claim(0, 1)(messages)
        args["evidence"][1]["observation"] = text
        return name, args

    run, reply, _ = run_chat(settings, skills, TASK, [WORK, WRITE, command, report, text])
    completed = [e for e in run["events"] if e["type"] == "task_outcome" and e["data"]["status"] == "completed"]
    if reported == 7:
        assert completed and run["status"] == "completed", reply
    else:
        assert not completed and run["status"] == "blocked"
        assert "7 passed" in reply and text not in reply, reply


def test_no_command_or_arbitrary_destination_after_denial(settings, skills):
    command = ("run_command", {"argv": [sys.executable, "-c", "print('unrelated')"]})
    other = ("write_file", {"path": "other.py", "content": "unrelated"})
    run, reply, _ = run_chat(settings, skills, "Implement a diagnostic in launch.py.",
                             [DENIED, command, other, "Done."])
    assert run["status"] == "blocked" and ".harness/launch.py" in reply
    assert [e["data"]["name"] for e in run["events"] if e["type"] == "tool_started"] == ["write_file"]
    assert not (settings.workspace / "other.py").exists()


def test_report_misrouted_to_ask_user_is_not_a_question(settings, skills):
    run, reply, _ = run_chat(settings, skills, TASK, [DENIED, ("ask_user", {"question": CHECKLIST})])
    assert run["status"] == "blocked" and ".harness/launch.py" in reply
    assert not any(e["type"] == "input_requested" for e in run["events"])


@pytest.mark.parametrize("prompt", ["Add a read-only Runtime Info feature.", "Read AGENTS.md. Implement a CLI feature."])
def test_requested_implementation_does_not_become_read_only(settings, skills, prompt):
    run, reply, _ = run_chat(settings, skills, prompt, ["Implemented."])
    assert run["status"] == "blocked", reply
