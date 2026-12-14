"""Exercise the Windows entry point and ordinary process tools on disposable data."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.request import urlopen

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.processes import ProcessTools, child_environment
from agent_harness.tests.test_task_recovery import run_chat


def test_process_failures_have_distinct_safe_attempts(settings, skills):
    processes = ProcessTools(settings.workspace, settings.execution, skills)
    with pytest.raises(HarnessError) as failed:
        asyncio.run(processes.run_command(["absent-tool-probe-137", "private-fixture-value"]))
    error = failed.value.as_dict()
    assert error["process_stage"] == "launch" and "not found" in error["message"]
    assert error["attempt_id"] in error["message"] and "private-fixture-value" not in str(error)
    result = asyncio.run(processes.run_command([sys.executable, "-c", "raise SystemExit(11)"]))
    assert result["process_stage"] == "exit" and result["exit_code"] == 11
    assert result["attempt_id"] != error["attempt_id"] and not result["ok"]


def test_failed_process_attempt_is_visible_in_the_original_chat(settings, skills):
    run, text, _ = run_chat(settings, skills, "Check the command in the current folder.", [
        ("run_command", {"argv": [sys.executable, "-c", "raise SystemExit(23)"]}), "Done.",
    ])
    assert run["status"] == "blocked"
    result = next(e["data"]["result"] for e in run["events"] if e["type"] == "tool_result")
    assert result["attempt_id"] in text and "exit code 23" in text


@pytest.mark.skipif(os.name != "nt", reason="Windows batch entry point")
def test_normal_windows_launch_and_failure_reports(tmp_path):
    source = Path(__file__).resolve().parents[2]
    project = tmp_path / "test application"
    (project / "scripts").mkdir(parents=True)
    for name in ["Start.bat", "Stop.bat", "scripts/windows_launch.cmd", "scripts/windows_launcher.py"]:
        shutil.copyfile(source / name, project / name)
    reports = project / ".harness/windows/attempts"
    secret = "private-fixture-value"

    def launch(action="Start", **options):
        old = set(reports.glob("*/startup.txt"))
        env = {**child_environment(), "AGENT_LAB_NO_BROWSER": "1", "AGENT_LAB_EPHEMERAL_PORT": "1",
               "AGENT_LAB_START_SECONDS": "25", "AGENT_LAB_PYTHON": sys.executable,
               "AGENT_HARNESS_MODEL_PROVIDER": "fake", **options}
        result = subprocess.run(["cmd.exe", "/d", "/c", action + ".bat"], creationflags=subprocess.CREATE_NO_WINDOW,
                                cwd=project, env=env, timeout=45, stdin=subprocess.DEVNULL, capture_output=True)
        report, = set(reports.glob("*/startup.txt")) - old
        content = report.read_text(encoding="ascii", errors="replace")
        assert secret not in content and secret.encode() not in result.stdout + result.stderr
        assert report.parent.name in content and f"launcher_exit={result.returncode}" in content
        return result.returncode, content

    code, report = launch(AGENT_LAB_PYTHON=str(tmp_path / (secret + ".exe")))
    assert code != 0 and "stage=interpreter" in report and "executable not found" in report
    package = project / "agent_harness"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "server.py").write_text(f"raise RuntimeError('{secret}')")
    code, report = launch()
    assert code != 0 and "stage=readiness" in report and "backend_exit=1" in report and "initialization" in report
    (package / "server.py").write_text("import time\ntime.sleep(60)")
    code, report = launch(AGENT_LAB_START_SECONDS="2")
    assert code != 0 and "timed out" in report and "backend_exit=" in report
    shutil.copytree(source / "agent_harness", package, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    code, report = launch()
    assert code == 0, report
    try:
        port = int(re.search(r"stage=ready port=(\d+)", report)[1])
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as response:
            from agent_harness import __version__
            assert json.load(response) == {"status": "ok", "version": __version__}
        repeat, same = launch()
        assert repeat == 0 and f"stage=ready port={port}" in same
    finally:
        assert launch("Stop")[0] == 0
    assert not (reports.parent / "ready-port").exists()
