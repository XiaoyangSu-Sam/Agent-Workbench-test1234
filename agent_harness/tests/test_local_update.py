"""Exercise local updates with disposable installations and synthetic private state."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen

import pytest

from agent_harness.config import Settings
from agent_harness.runtime.processes import child_environment
from agent_harness.runtime.skills import SkillRegistry
from agent_harness.store import Store, service_lock
from scripts import local_update as u
from scripts.check_candidate import runtime

SOURCE = Path(__file__).resolve().parents[2]
PAGE = "agent_harness/static/index.html"
EXTRA = "agent_harness/bundled_skills/sample/references/guide.md"


@pytest.mark.parametrize("name", ["../app.py","C:/app.py","docs/aux.txt","docs/ok. ","scripts/../x.py",
                                  "config/model.yaml","skills/private/SKILL.md","docs/data.sqlite","chat/a.txt",
                                  "web/.env","workspace/README.md","web/a:b.js"])
def test_disallowed_file(name):
    with pytest.raises(u.Hold):
        u.check_name(name)


def test_build_path_keeps_nested_resources_short_and_reads_old_selections(tmp_path, monkeypatch):
    from agent_harness.runtime import tools
    from agent_harness.runtime.paths import installation_root

    installation = tmp_path / "Agent Lab"
    current = u.build_path(installation, "a" * 16)
    longest = max(u.inventory(SOURCE), key=len)
    assert len(str((current / longest).relative_to(installation))) < 130
    legacy = u.build_path(installation, "a" * 32)
    assert legacy == installation / u.STATE / "builds" / ("a" * 32)
    for program in (current, legacy):
        assert installation_root(program) == installation
        monkeypatch.setattr(tools, "RUNNING_SOURCE", program)
        assert tools.live_source_workspace(installation / "agent_harness")
        assert not tools.live_source_workspace(installation / "workspace")
    with pytest.raises(u.Hold):
        u.build_path(installation, "../another-build")


def test_duplicate_case_and_baseline():
    with pytest.raises(u.Hold, match="Duplicate"):
        u.validate([*u.REQUIRED,"scripts/PROBE.py","scripts/probe.py"])
    with pytest.raises(u.Hold, match="Incomplete"):
        u.validate(["README.md"])


@pytest.fixture
def installation(tmp_path):
    a = tmp_path / "Owner A 测试"
    # Simulate an installation of the current program, even when running in
    # an edited developer checkout with an older, operator-owned inventory.
    # Only these additional runtime modules belong in the disposable image.
    modules = ("argument_feedback", "progress", "project_rules", "python_checks",
               "runner_selection", "runner_values", "workspace_intent")
    names = set(u.inventory(SOURCE)) | {f"agent_harness/runtime/{name}.py" for name in modules}
    image = u.hashes(u.inspect(SOURCE, names))
    u.copy_program(SOURCE, a, image)
    (a / u.INDEX).write_bytes(u.encode(image))
    b = tmp_path / "Development B"
    u.develop(a, b)
    (b / EXTRA).parent.mkdir(parents=True)
    (b / EXTRA).write_text("Approved companion", encoding="utf-8")
    (b / PAGE).write_bytes((b / PAGE).read_bytes().replace(b"</body>", b"<p>Local build example</p></body>"))
    return a, b, tmp_path / "Update folder"


def test_recheck_and_conflicts(installation):
    a,b,folder = installation
    review = u.proposal(b, [EXTRA])
    u.export(b, folder, review)
    original = u.preview(a, folder)
    assert set(original["changes"]) == {EXTRA,PAGE}
    assert not (a / u.SELECT).exists()
    for path, value in [(b / EXTRA,b"unreviewed"),(a / PAGE,b"customization"),(folder / EXTRA,b"altered")]:
        path.write_bytes(value)
    with pytest.raises(u.Hold, match="tested revision"):
        u.export(b, folder.parent / "another", review)
    with pytest.raises(u.Hold, match="integrity"):
        u.preview(a,folder)
    (folder / EXTRA).write_bytes(b"Approved companion")
    with pytest.raises(u.Hold, match="conflict"):
        u.preview(a,folder)
    with pytest.raises(u.Hold, match="separate"):
        u.preview(a,a)
    (folder / "unknown.txt").write_bytes(b"extra")
    with pytest.raises(u.Hold, match="Unexpected"):
        u.preview(a,folder)
    assert not (a / u.SELECT).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows switch and launcher")
def test_preflight_failure_and_interruption(installation, monkeypatch):
    a,b,folder = installation
    dep = b / "pyproject.toml"
    before = dep.read_bytes()
    dep.write_bytes(before.replace(b"dependencies = [",b'dependencies = ["missing-package",',1))
    bad = b.parent / "missing dependency"
    u.export(b,bad,u.proposal(b,[EXTRA]))
    with pytest.raises(u.Hold,match="Dependency"):
        u.preview(a,bad)
    dep.write_bytes(before)
    (b / "agent_harness/server.py").write_bytes(b"raise RuntimeError('synthetic startup failure')")
    u.export(b,folder,u.proposal(b,[EXTRA]))
    with pytest.raises(u.Hold,match="startup"):
        u.switch(a,folder,u.preview(a,folder))
    assert not (a / u.SELECT).exists()
    (b / "agent_harness/server.py").write_bytes((a / "agent_harness/server.py").read_bytes())
    good = b.parent / "fixed"
    u.export(b,good,u.proposal(b,[EXTRA]))
    plan = u.preview(a,good)
    with service_lock(a/".harness"):
        with pytest.raises(u.Hold,match="active"):
            u.switch(a,good,plan)
    def interrupt(*args):
        raise OSError("synthetic interruption before replacement")
    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError,match="interruption"):
        u.switch(a,good,plan)
    assert u.active_source(a) == a


@pytest.mark.skipif(os.name != "nt", reason="Windows batch entry points")
def test_offline_operator_switch_and_rollback(installation):
    a,b,folder = installation
    marker = ("synthetic-private-" + os.urandom(12).hex()).encode()
    private = {"config/model.yaml":b"default_model: cedar\nmodels:\n  cedar:\n    provider: fake\n# " + marker,
               "workspace/learned.txt":marker, "skills/owner/SKILL.md":b"# Local\n" + marker,
               ".git/index":marker, "chat/owner.txt":marker}
    for root in [a,b]:
        for name, data in private.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    store = Store(a / ".harness/runs.sqlite3")
    sid = store.create_session()["id"]
    store.save_messages(sid, [{"role":"user","content":"Private legacy message"}])
    env = {**child_environment(),"AGENT_LAB_PYTHON":sys.executable,"AGENT_LAB_NO_BROWSER":"1",
           "AGENT_LAB_EPHEMERAL_PORT":"1"}
    def batch(command, answer="", success=True):
        result = subprocess.run("cmd.exe /d /c " + command,cwd=a,env=env,capture_output=True,
                                input=answer.encode(),timeout=120,creationflags=subprocess.CREATE_NO_WINDOW)
        assert (result.returncode == 0) == success, (command,result.stdout[-500:],result.stderr[-300:])
        return result.stdout
    def start(active):
        port = int(re.search(rb":(\d+)/",batch("Start.bat"))[1])
        info = asyncio.run(runtime(port))
        assert Path(info["source"]) == active and Path(info["root"]) == a and Path(info["workspace"]) == a/"workspace"
        with urlopen(f"http://127.0.0.1:{port}/",timeout=10) as page:
            assert (b"Local build example" in page.read()) == (active != a)
    transfer = 'Update.bat "..\\Update folder"'
    u.export(b,folder,u.proposal(b,[EXTRA]))
    assert all(marker not in p.read_bytes() for p in folder.rglob("*") if p.is_file())
    try:
        start(a)
        assert b"Cancelled" in batch(transfer,"\n")
        assert b"active" in batch(transfer,"APPLY\n",False)
        assert not (a/u.SELECT).exists()
    finally:
        batch("Stop.bat")
    assert b"switched pending restart" in batch(transfer,"APPLY\n")
    assert b"Unchanged" in batch(transfer)
    # Work only with an isolated computer-side selection. No dependency on B or the transfer folder.
    stage = u.active_source(a)
    assert stage.is_relative_to(a) and (stage/EXTRA).is_file()
    assert not any(str(p).encode() in (a/u.SELECT).read_bytes() for p in [folder,b])
    try:
        # Prevent either external source from serving the program during real startup.
        import _winapi
        handles = [_winapi.CreateFile(str(root / name), 0x80000000, 0, 0, 3, 0, 0)
                   for root in (b,folder) for name in (PAGE, "agent_harness/server.py")]
        try:
            start(stage)
        finally:
            for handle in handles:
                _winapi.CloseHandle(handle)
        assert Settings(a).default_model == "cedar"
        assert store.session(sid)["messages"][0]["content"] == "Private legacy message"
        assert marker.decode() in SkillRegistry.installed(a / "skills").read_skill("owner")["instructions"]
        assert all((a / name).read_bytes() == data for name,data in private.items())
        next_b = a.parent / "Next B"
        u.develop(a,next_b)
        assert (next_b/PAGE).read_bytes() == (stage/PAGE).read_bytes()
        reports = list((a / u.STATE / "receipts").glob("*.json"))
        assert any(json.loads(p.read_bytes())["status"] == "verified" for p in reports)
        assert not any(marker in p.read_bytes() for p in reports)
    finally:
        batch("Stop.bat")
    batch("Update.bat --previous","APPLY\n")
    assert u.active_source(a) == a
    try:
        start(a)
    finally:
        batch("Stop.bat")
