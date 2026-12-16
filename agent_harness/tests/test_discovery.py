"""Ordinary chat, normal role checks and scripted model decisions."""
import pytest

from agent_harness.runtime import tools
from agent_harness.tests.test_task_recovery import run_chat


REQUEST = ("Clicking the connection indicator in the frontend checks the selected model. "
           "Find what controls it and what a menu would change.")
ASK = "Could you provide the source file path?"
DECISION = "Should I close the tab or stop the server?"
READ = ("read_file", {"path": "README.md"})


@pytest.mark.parametrize("mode", ["native", "json"])
@pytest.mark.parametrize("live", [False, True])
def test_discover_renamed_control_and_keep_user_decision(settings, skills, monkeypatch, mode, live):
    root = settings.workspace
    if live:
        monkeypatch.setattr(tools, "RUNNING_SOURCE", root)
    (root / "README.md").write_text("Welcome")
    (root / "noise.js").write_text("check\n" * 101)
    files = {"widget.html": '<button id="signal">Connection</button>', "bind.js": "signal.onclick = ping",
             "probe.js": "function ping() { return selected.test() }", "look.css": "#signal {color:red}"}
    (root / "ui").mkdir()
    for name, data in files.items():
        (root / "ui" / name).write_text(data)
    steps = [READ, ("ask_user", {"question": ASK}), ("search_files", {"query": "check"}), ASK,
             ("search_files", {"path": "ui", "query": "connection", "ignore_case": True}), ASK,
             *(("read_file", {"path": "ui/" + name}) for name in files)]
    if live:
        steps.append(("write_file", {"path": "ui/unsafe.js", "content": "stop()"}))
        steps.append("Which separate development folder should I use?")
    else:
        steps.append(DECISION)
    result, reply, calls = run_chat(settings, skills, REQUEST, steps, mode=mode)
    events = [e["data"] for e in result["events"] if e["type"] == "tool_result"]
    assert any(e["name"] == "list_files" for e in events)
    assert any(e.get("result", {}).get("truncated") for e in events)
    assert "ui/widget.html" in calls[6] and "incomplete" in calls[4]
    assert set(files) == {e["result"]["path"][3:] for e in events if e["name"] == "read_file"
                          and e["result"]["path"].startswith("ui/")}
    assert result["status"] == "needs_input", reply
    assert ("development folder" if live else DECISION) in reply
    assert not (root / "ui/unsafe.js").exists()


def test_missing_checkout_and_repeat(settings, skills):
    (settings.workspace / "README.md").write_text("Welcome")
    result, reply, _ = run_chat(settings, skills, REQUEST, [READ, ASK])
    assert result["status"] == "needs_input" and "authorized project root" in reply
    (settings.workspace / "main.js").write_text("connect()")
    result, reply, calls = run_chat(settings, skills, REQUEST, [("search_files", {"query":"connect"}), ASK])
    assert result["status"] == "blocked" and "main.js" in reply and len(calls) <= 4


def test_visible_scope_and_truncated_walk(settings, monkeypatch):
    from agent_harness.runtime import paths
    from agent_harness.runtime.files import FileTools
    root = settings.workspace
    (root / "a.py").write_text("SomeName")
    files = FileTools(root, settings.state_dir)
    assert not files.search_files("somename")["matches"]
    assert files.search_files("somename",ignore_case=True)["matches"]
    def walk(path, *, followlinks, onerror):
        onerror(PermissionError())
        yield str(root), [], ["a.py"] * 2001
    monkeypatch.setattr(paths.os, "walk", walk)
    found = files.search_files("absent")
    assert found["walk_limit"] and found["truncated"] and found["access_errors"] == 1 and not found["matches"]
