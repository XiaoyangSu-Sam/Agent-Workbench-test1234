"""Scripted decisions, real ordinary chat entry, workspace operations and scenario processes."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

import pytest

from agent_harness.tests.test_task_recovery import run_chat

OLD = "print('legacy output')\n"
BROKEN = "import sys\nprint('NEW' if sys.argv[1] == 'new' else 'legacy output changed')\n"
FIXED = BROKEN.replace("output changed", "output")
PROMPT = "Add a CLI feature in cli.py for the new option."
NEW = {"behavior": "Use the new option", "argv": [sys.executable, "-B", "cli.py", "new"], "expected": "NEW"}
EXISTING = {"behavior": "Use the old option", "argv": [sys.executable, "-B", "cli.py", "old"], "expected": "legacy output"}


def prepare(settings, protected=(), path="cli.py", scenario=NEW, old=OLD):
    (settings.workspace / path).write_bytes(old.encode())
    return [("read_file", {"path": path}), ("plan_feature", {
        "owner": path, "targets": [path], "impact": "shared" if protected else "isolated",
        "reason": "The user entry point dispatches these options.", "scenario": scenario, "protected": list(protected),
    })]


def write(new, old=OLD, path="cli.py"):
    return "write_file", {"path": path, "content": new, "expected_sha256": hashlib.sha256(old.encode()).hexdigest()}


def run(case):
    return "run_command", {"argv": case["argv"]}


def verdict(packets, approved=True, finding="The observed behavior matches the requested change."):
    def inspect(messages):
        assert len(messages) == 2 and "Independently review" in messages[0]["content"]
        packet = json.loads(messages[1]["content"])
        assert packet["diff"][0]["diff"] and packet["request"] and packet["observations"]
        packets.append(packet)
        return json.dumps({"revision": packet["revision"], "approved": approved,
                           "candidate_approved": approved, "answer_approved": approved, "presentation": "ordinary",
                           "findings": [] if approved else [finding], "explanation": finding if approved else ""})
    return inspect


def test_isolated_feature_one_trial(settings, skills):
    packets = []
    result, reply, _ = run_chat(settings, skills, PROMPT, [
        *prepare(settings), write(FIXED), run(NEW), "Done.", verdict(packets),
    ])
    assert result["status"] == "completed", (result["error"], reply)
    assert "Ready for user testing" in reply and "User acceptance is pending" in reply
    assert len(packets) == len(packets[0]["observations"]) == 1
    assert packets[0]["observations"][0]["actual"] == "NEW"


def test_report_and_final_reply_reuse_one_independent_verdict(settings, skills):
    packets = []

    def complete(messages):
        receipts = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
        return "report_task_outcome", {"status": "completed", "evidence": [
            {"criterion": 1, "receipt": receipts[-2]["receipt"], "observation": "Changed cli.py."},
            {"criterion": 2, "receipt": receipts[-1]["receipt"], "observation": "The new option prints NEW."},
        ]}

    work = ("report_task_outcome", {"status": "working", "goal": PROMPT,
                                     "criteria": ["Modify cli.py.", "Observe the new option."]})
    result, reply, _ = run_chat(settings, skills, PROMPT, [
        work, *prepare(settings), write(FIXED), run(NEW), complete, verdict(packets), "Ready.",
    ])
    assert result["status"] == "completed", (result["error"], reply)
    assert len(packets) == 1 and "Ready for user testing" in reply
    assert any(e["type"] == "task_outcome" and e["data"]["status"] == "completed" for e in result["events"])


def test_shared_feature_detects_changed_legacy_output_even_with_successful_exit(settings, skills):
    packets = []
    result, reply, calls = run_chat(settings, skills, PROMPT + " Preserve the old option.", [
        *prepare(settings, [EXISTING]), run(EXISTING), write(BROKEN), run(NEW), run(EXISTING), "Done.",
        write(FIXED, BROKEN), run(NEW), run(EXISTING), "Repaired.", verdict(packets),
    ])
    assert result["status"] == "completed", (result["error"], reply)
    assert "legacy output changed" in calls[7] and "Failed example" in calls[7]
    assert [v["actual"] for v in packets[0]["observations"]] == ["NEW", "legacy output"]
    assert len(packets) == 1 and "legacy output changed" not in reply


def test_green_unrelated_suite_cannot_hide_missing_behavior(settings, skills):
    packets = []
    (settings.workspace / "test_other.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    incomplete = "print('NEW')\n"
    fixed = "import sys\nprint('NEW' if sys.argv[1] == 'new' else 'unknown option')\n"
    green = ("run_command", {"argv": [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "test_other.py"]})
    bad = "Input 'invalid' prints NEW. It must print unknown option."

    def inspect_candidate(messages):
        packet = json.loads(messages[1]["content"])
        assert "unknown option" in packet["request"]
        covered = ("unknown option" in packet["diff"][0]["diff"] and any(
            r["actual"] == "unknown option" and r["argv"][-1] == "invalid" for r in packet["additional_runs"]))
        return verdict(packets, covered, "Invalid input was exercised." if covered else bad)(messages)

    result, reply, calls = run_chat(settings, skills, PROMPT + " Reject invalid inputs with unknown option.", [
        *prepare(settings), write(incomplete), green, run(NEW), "Done.", inspect_candidate,
        write(fixed, incomplete), run(NEW),
        ("run_command", {"argv": [sys.executable, "-B", "cli.py", "invalid"]}), "Repaired.", inspect_candidate,
    ])
    assert result["status"] == "completed", (result["error"], reply)
    assert bad in calls[7] and len(packets) == 2
    assert packets[1]["additional_runs"][0]["actual"] == "unknown option"
    assert packets[0]["tests"][0]["passed"] == 1 and not packets[1]["tests"]
    assert packets[0]["revision"] != packets[1]["revision"]
    assert "unknown option" not in packets[0]["diff"][0]["diff"] and "unknown option" in packets[1]["diff"][0]["diff"]


@pytest.mark.parametrize("case", ["no_baseline", "stale", "bad_review", "no_trial"])
def test_feature_checks_fail_closed(settings, skills, case):
    if case == "no_baseline":
        steps = [*prepare(settings, [EXISTING]), write(FIXED)]
    elif case == "stale":
        steps = [*prepare(settings), write(BROKEN), run(NEW), write(FIXED, BROKEN)]
    elif case == "bad_review":
        steps = [*prepare(settings), write(FIXED), run(NEW), "Done.", '{"approved": true}']
    else:
        steps = [*prepare(settings), write(FIXED)]
    result, reply, _ = run_chat(settings, skills, PROMPT, steps + ["Done."])
    assert result["status"] == "blocked" and "Ready for user testing" not in reply
    if case == "no_baseline":
        assert (settings.workspace / "cli.py").read_bytes() == OLD.encode()


@pytest.mark.skipif(os.name != "nt", reason="Windows startup pilot")
def test_chat_implements_and_exercises_startup_diagnostic(settings, skills):
    source = Path(__file__).resolve().parents[2]
    path = "scripts/windows_launch.cmd"
    (settings.workspace / "scripts").mkdir()
    shutil.copyfile(source / "Start.bat", settings.workspace / "Start.bat")
    shutil.copyfile(source / "scripts/windows_launcher.py", settings.workspace / "scripts/windows_launcher.py")
    (settings.workspace / "trial.cmd").write_text(
        '@echo off\nset "AGENT_LAB_PYTHON=%CD%\\missing.exe"\ncall Start.bat >nul\n'
        'if not errorlevel 1 exit /b 2\n'
        'for /d %%a in (.harness\\windows\\attempts\\*) do (\n'
        'findstr /c:"Configured Python executable not found" "%%a\\startup.txt" && exit /b 0\n)\nexit /b 3\n',
        encoding="ascii")
    case = {"behavior": "Launch with a missing interpreter", "argv": ["cmd.exe", "/d", "/c", "trial.cmd"],
            "expected": "Configured Python executable not found"}
    old = "@exit /b 1\n"
    packets = []
    result, reply, _ = run_chat(settings, skills, "Implement a startup diagnostic for a missing Python executable.", [
        *prepare(settings, (), path, case, old), write((source / path).read_text(encoding="utf-8"), old, path),
        run(case), "Done.", verdict(packets),
    ])
    assert result["status"] == "completed", (result["error"], reply)
    assert case["expected"] in packets[0]["observations"][0]["actual"]
