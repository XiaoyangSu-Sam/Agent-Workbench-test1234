"""Exercise the normal local launcher without borrowing the operator's service or data."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime import tools
from agent_harness.runtime.processes import child_environment, stop_tree
from agent_harness.tests.test_workbench import client_for
from scripts import check_candidate as checker


SOURCE = Path(__file__).resolve().parents[2]


def test_live_source_is_inspect_only_and_development_workspace_is_writable(settings, skills, monkeypatch):
    live = settings.workspace
    (live / "agent_harness").mkdir()
    (live / "agent_harness/__main__.py").write_text("# live")
    monkeypatch.setattr(tools, "RUNNING_SOURCE", live)
    registry = tools.ToolRegistry(settings, skills)
    registry.validate("read_file", {"path": "agent_harness/__main__.py"})
    for name, arguments in [("write_file", {"path": "source.py", "content": "bad"}),
                            ("run_command", {"argv": ["python", "-V"]})]:
        with pytest.raises(HarnessError, match="separate development"):
            registry.validate(name, arguments)
    settings.execution.workspace_root = "dev"
    (settings.workspace / "agent_harness").mkdir(parents=True)
    (settings.workspace / "agent_harness/__main__.py").write_text("# dev")
    development = tools.ToolRegistry(settings, skills)
    assert str(live) in development.development_context and str(settings.workspace) in development.development_context
    asyncio.run(development.call("write_file", {"path": "source.py", "content": "candidate"}))
    assert (settings.workspace / "source.py").read_text() == "candidate"
    assert not (live / "source.py").exists()


def test_runtime_identity_is_local_and_authenticated(settings):
    with client_for(settings.root) as client:
        assert client.get("/api/development/runtime", headers={"x-harness-token": ""}).status_code == 403
        result = client.get("/api/development/runtime").json()
        assert Path(result["source"]) == SOURCE
        assert Path(result["root"]) == settings.root
        assert Path(result["workspace"]) == settings.workspace
        assert result["pid"] == os.getpid()


def test_prepare_uses_working_bytes_and_keeps_index_and_private_state(tmp_path):
    live, dev = tmp_path / "live", tmp_path / "dev"
    (live / "agent_harness").mkdir(parents=True)
    entry = live / "agent_harness/__main__.py"
    entry.write_bytes(b"# staged\n")
    subprocess.run(["git", "init", "-q"], cwd=live, check=True)
    subprocess.run(["git", "add", "agent_harness/__main__.py"], cwd=live, check=True)
    index = (live / ".git/index").read_bytes()
    entry.write_bytes(b"# local work\n")
    (live / "new.py").write_bytes(b"# extra\n")
    for name in ["config/model.yaml", "chat/one/transcript.md", ".harness/runs.sqlite3", "skills/private/SKILL.md"]:
        target = live / name
        target.parent.mkdir(parents=True)
        target.write_bytes(b"private fixture")
        with pytest.raises(checker.CheckFailed):
            checker.prepare(live, dev, [name])
    for path in [live, live / "nested", tmp_path]:
        with pytest.raises(checker.CheckFailed):
            checker.prepare(live, path)
    assert checker.prepare(live, dev, ["new.py"]) == 2
    assert (dev / "agent_harness/__main__.py").read_bytes() == entry.read_bytes()
    assert (dev / "new.py").read_bytes() == b"# extra\n"
    assert (live / ".git/index").read_bytes() == index
    assert (live / "chat/one/transcript.md").read_bytes() == b"private fixture"
    assert not any((dev / name).exists() for name in [".git", ".harness", "chat", "skills", "config"])
    with pytest.raises(checker.CheckFailed, match="new directory"):
        checker.prepare(live, dev)


def test_real_candidate_command_checks_both_services_and_stops_owned_processes(tmp_path):
    async def scenario():
        live = tmp_path / "working-state"
        (live / "workspace").mkdir(parents=True)
        (live / "workspace/sample.txt").write_text("Offline working fixture")
        port = checker.free_port()
        flags = {"creationflags": 0x08000000} if os.name == "nt" else {"start_new_session": True}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "agent_harness", "--demo", "--root", str(live), "--port", str(port),
            cwd=SOURCE, env=child_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, **flags)
        try:
            original = await checker.wait_ready(proc, port, SOURCE, live, 30)
            cli = [sys.executable, "-B", "scripts/check_candidate.py", "--working-port", str(port)]
            async def invoke(*args):
                return await asyncio.to_thread(subprocess.run, [*cli, *args], cwd=SOURCE, timeout=60,
                                               env=child_environment(), text=True, capture_output=True, **flags)

            candidate = tmp_path / "candidate"
            # Use the exact working files including this candidate's new, unstaged modules.
            if not (SOURCE / ".git").exists():
                pytest.skip("Preparing a development copy needs the source Git checkout.")
            # A development checkout can have untracked runtime modules. Include only known
            # program paths so private files in the checkout stay outside the disposable copy.
            modules = (
                "article_plan", "browser_targets", "confluence_dom_vision", "confluence_reader",
                "edge_actions", "edge_controls", "edge_image_ocr", "edge_native_input", "edge_vision_capture",
                "runtime/article_task", "runtime/coding_evidence", "runtime/confluence_links",
                "runtime/confluence_vision", "runtime/edge_task", "runtime/visual_controls", "edge_button_capture",
                "local_button_capture", "runtime/local_buttons", "browser_semantics", "runtime/browser_plan",
                "runtime/progress", "runtime/project_rules", "runtime/python_checks", "runtime/workspace_intent",
                "runtime/argument_feedback", "runtime/runner_selection", "runtime/runner_values",
            )
            extra = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--",
                                    *(f"agent_harness/{module}.py" for module in modules), "scripts/check_candidate.py"],
                                   cwd=SOURCE, check=True, capture_output=True, text=True).stdout.splitlines()
            prepared = await invoke("--prepare", "--candidate", str(candidate),
                                    *(arg for name in extra for arg in ("--include", name)))
            assert prepared.returncode == 0, prepared.stderr
            healthy = await invoke("--candidate", str(candidate))
            assert healthy.returncode == 0, healthy.stderr
            info = json.loads(healthy.stdout)
            assert info["stopped"] and info["port"] != port
            assert Path(info["candidate"]["source"]) == candidate
            assert Path(info["candidate"]["root"]) != live
            assert not (candidate / ".harness").exists()
            assert info["working"] == original
            with pytest.raises(OSError):
                await asyncio.open_connection("127.0.0.1", info["port"])

            for code, message in [("raise SystemExit(17)", "exit 17"),
                                  ("import time\ntime.sleep(60)", "timed out")]:
                # Only the disposable candidate's entry point changes.
                (candidate / "agent_harness/__main__.py").write_text(code)
                failed = await invoke("--candidate", str(candidate), "--timeout", "8" if message == "exit 17" else "2")
                assert failed.returncode and message in failed.stderr, failed.stderr
                assert "Working service verified after check." in failed.stderr
                assert proc.returncode is None and await checker.runtime(port) == original
            assert (live / "workspace/sample.txt").read_text() == "Offline working fixture"
        finally:
            await stop_tree(proc)
            assert proc.returncode is not None

    asyncio.run(scenario())
