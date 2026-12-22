"""Disposable installations and synthetic release metadata only."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from agent_harness.server import create_app

ORIGIN = "https://git.example.org/group/app.git"
FOLDER = "https://example.sharepoint.com/sites/Tools/Shared%20Documents/Releases"
PATH = "/api/update-notification"


def test_service_returns_one_authenticated_notice_without_blocking_health(settings, monkeypatch):
    from agent_harness import startup_notice as host
    from agent_harness.update_notification import Result
    entered, release = threading.Event(), threading.Event()
    calls = []

    def delayed(window, settings):
        calls.append(1)
        entered.set()
        assert release.wait(3)
        return Result("zip", "new", "v3.10", FOLDER)

    monkeypatch.setattr(host, "read", delayed)
    app = create_app(settings.root)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert entered.wait(1)
        assert client.get("/health").json()["status"] == "ok"
        assert client.post(PATH).status_code == 403
        client.headers["x-harness-token"] = app.state.token
        assert client.post(PATH, headers={"origin": "https://other.example.org"}).status_code == 403
        release.set()
        assert client.post(PATH).json()["detail"] == "v3.10"
        assert client.post(PATH).json() == {}
        state = client.get(PATH + "/status").json()
        assert state["status"] == "new" and state["provider"] == "zip"
        assert state["complete"] is True and state["elapsed_ms"] >= 0
        assert set(state) == {"status", "provider", "complete", "elapsed_ms"}
        assert calls == [1]


@pytest.mark.parametrize("version, edition, name, expected", [
    ("3.00", None, "tool-win64-v3.01.zip", "new"),
    ("3.9", None, "tool-win64-v3.10.ZIP", "new"),
    ("3.10", None, "tool-win64-v3.9.zip", "unchanged"),
    ("3.10", None, "tool-win64-v3.10.0.zip", "unchanged"),
    ("3.10", None, "tool-win64-v3.10-r8.zip", "unavailable"),
    ("3.10", 7, "tool-win64-v3.10-r8.zip", "new"),
    ("3.10", 7, "tool-win64-v3.10.zip", "unavailable"),
    ("3.10", 7, "tool-win64-v3.10-r7.zip", "unchanged"),
    ("3.10", 8, "tool-win64-v3.10-r7.zip", "unchanged"),
])
def test_version_and_edition(version, edition, name, expected):
    from agent_harness.update_notification import compare_zip
    result = compare_zip([name, "other-win64-v9.99.zip", "tool-win64-v9.99-beta.zip",
                          "tool-win32-v9.99.zip", "~tool-win64-v9.99.zip", "tool-win64-v9.zip.tmp"],
                         "tool-win64", version, edition)
    assert result.status == expected
    assert bool(result.detail) == (expected == "new")


def test_zip_highest_complete_match_and_no_guess():
    from agent_harness.update_notification import compare_zip
    assert compare_zip([], "tool", "1.0").status == "unavailable"
    assert compare_zip(["tool-v2.03.zip", "tool-v2.10.zip", "tool-v2.9.zip"], "tool", "1.0").detail == "v2.10"


def test_git_baseline_same_pr_later_acknowledgement_and_product_isolation(tmp_path):
    from agent_harness.update_notification import compare_pr
    def check(n, *, product="one", sha="a"):
        refs = "".join(f"{sha * 40}\trefs/pull/{i}/head\n" for i in n)
        return compare_pr(refs, tmp_path, product, ORIGIN)
    assert check([9]).status == "baseline"
    assert check([9], sha="b").status == "unchanged"
    assert check([9, 10]).url == "https://git.example.org/group/app/pull/10"
    assert check([11, 12, 9]).detail == "New pull request #12"
    assert check([12], product="two").status == "baseline"
    pending = check([12])
    assert pending.status == "new"
    pending.acknowledge()
    assert check([12]).status == "unchanged"
    assert check([13]).status == "new"
    assert ORIGIN not in "".join(p.read_text() for p in tmp_path.rglob("*.json"))


def test_git_empty_partial_and_corrupt_state(tmp_path):
    from agent_harness.update_notification import compare_pr
    good = "a" * 40 + "\trefs/pull/41/head\n"
    assert compare_pr("", tmp_path, "test", ORIGIN).status == "unavailable"
    assert compare_pr(good + "bad", tmp_path, "test", ORIGIN).status == "partial"
    assert not list(tmp_path.glob("*.json"))
    assert compare_pr(good, tmp_path, "test", ORIGIN).status == "baseline"
    next(tmp_path.glob("*.json")).write_text("{")
    assert compare_pr(good, tmp_path, "test", ORIGIN).status == "baseline"
    assert compare_pr(good, tmp_path, "seeded", ORIGIN, initial_pr=40).status == "new"


def test_background_deadline_tab_race_and_shutdown(tmp_path):
    from agent_harness.update_notification import Result, StartupCheck
    async def run():
        service = StartupCheck()
        service.start(lambda window: Result("git", "new", "New pull request #7", ORIGIN))
        pair = await asyncio.gather(service.claim(), service.claim())
        assert sum(r is not None for r in pair) == 1
        service.close()
        late = StartupCheck(seconds=0.15)
        def slow(window):
            window.run([sys.executable, "-c", "import time; time.sleep(10)"])
            return Result("zip", "new", "too late")
        late.start(slow)
        assert await asyncio.wait_for(late.claim(), 2) is None
        assert late.status == "timed_out"
        late.close()
        stopped = StartupCheck()
        stopped.start(slow)
        stopped.close()
        assert await stopped.claim() is None
    asyncio.run(run())


def test_bat_zip_does_not_scan_parent_repository_or_task_workspace(settings, monkeypatch):
    from agent_harness import startup_notice as host
    from agent_harness.update_notification import Window
    root = settings.root
    # Fix the installed version along with the two simulated release names.
    monkeypatch.setattr(host, "__version__", "0.13.8")
    monkeypatch.setattr(host, "PROGRAM", root)
    monkeypatch.setenv("AGENT_LAB_LAUNCH_ID", "1-2-3-4")
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    (root / "config").mkdir()
    folder = root / "releases"
    folder.mkdir()
    (folder / "agent-lab-win64-v0.13.9.zip").touch()
    (folder / "agent-lab-win64-v0.14.0.zip").mkdir()
    (settings.workspace / "agent-lab-win64-v9.99.zip").touch()
    data = {"git": {"origin": ORIGIN}, "zip": {"directory": str(folder), "prefix": "agent-lab-win64"}}
    (root / "config/update-notifications.yaml").write_text(json.dumps(data), encoding="utf-8")
    settings.models["demo"].provider = "openai_compatible"
    settings.models["demo"].endpoint = "https://example.org/v1"
    assert host.read(Window(5), settings).detail == "v0.13.9"
    monkeypatch.delenv("AGENT_LAB_LAUNCH_ID")
    assert host.read(Window(5), settings).status != "new"
    monkeypatch.setenv("AGENT_LAB_LAUNCH_ID", "1-2-3-4")
    settings.models["demo"].provider = "fake"
    assert host.read(Window(5), settings).status == "suppressed"
    settings.models.clear()
    assert host.read(Window(5), settings).status == "suppressed"


@pytest.mark.parametrize("url", [
    "https://example.sharepoint.com.evil.example/sites/Tools/Library/Folder",
    "https://user@example.sharepoint.com/sites/Tools/Library/Folder",
    "https://example.sharepoint.com/sites/Tools/Library/../Folder",
    "https://example.sharepoint.com/sites/Tools/Library/%2fother",
    "https://example.sharepoint.com/:f:/s/tools/opaque",
    "https://example.sharepoint.com/sites/Tools/Library/Forms/AllItems.aspx?id=other",
    "https://example.sharepoint.com/sites/Tools/Library/v1.zip",
    "http://example.sharepoint.com/sites/Tools/Library/Folder",
])
def test_reject_ambiguous_folder(url):
    from agent_harness.update_notification.readers import sharepoint_target
    with pytest.raises(ValueError):
        sharepoint_target(url)


def test_sharepoint_only_reads_the_named_folder():
    from agent_harness.update_notification.readers import sharepoint_target
    page, api = sharepoint_target(FOLDER)
    assert page == "https://example.sharepoint.com/sites/Tools/Shared%20Documents/Forms/AllItems.aspx?id=%2Fsites%2FTools%2FShared%20Documents%2FReleases"
    assert api.endswith("GetFolderByServerRelativePath(decodedUrl='/sites/Tools/Shared%20Documents/Releases')/Files?$select=Name&$top=500")


@pytest.mark.skipif(not shutil.which("git"), reason="Uses a local Git repository")
def test_developer_root_and_origin_with_real_pull_refs(settings, monkeypatch):
    from agent_harness import startup_notice as host
    from agent_harness.update_notification import Window
    root = settings.root
    monkeypatch.setattr(host, "PROGRAM", root)
    monkeypatch.delenv("AGENT_LAB_LAUNCH_ID", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(root / "user"))
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    settings.models["demo"].provider = "openai_compatible"
    settings.models["demo"].endpoint = "https://example.org/v1"
    (root / "config").mkdir()
    (root / "config/update-notifications.yaml").write_text(
        json.dumps({"git": {"origin": ORIGIN, "initial_pr": 8}}))

    def git(*args, data=None):
        return subprocess.check_output(["git", *args], cwd=root, input=data).decode().strip()

    git("init", "-q")
    git("remote", "add", "origin", "https://git.example.org/group/different.git")
    oid = git("hash-object", "-w", "--stdin", data=b"local fixture")
    for number in [9, 10]:
        git("update-ref", f"refs/pull/{number}/head", oid)

    class LocalRemote(Window):
        calls = 0

        def run(self, args, **kwargs):
            # Substitute the local fixture only at the transport boundary.
            if "ls-remote" in args:
                self.calls += 1
                assert args[-3:] == ["ls-remote", "origin", "refs/pull/*/head"]
                env = kwargs["env"]
                assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "Never"
                assert "GIT_DIR" not in env and "GIT_TRACE" not in env
                args = [args[0], "ls-remote", str(root), args[-1]]
            return super().run(args, **kwargs)

    monkeypatch.setenv("GIT_DIR", str(root / "other"))
    monkeypatch.setenv("GIT_TRACE", "1")
    check = LocalRemote(5)
    assert host.read(check, settings).status == "suppressed"
    assert check.calls == 0
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_TRACE")
    git("remote", "set-url", "origin", ORIGIN)
    result = host.read(check, settings)
    assert result.detail == "New pull request #10" and check.calls == 1
    result.acknowledge()
    assert host.read(check, settings).status == "unchanged"
    assert git("rev-parse", "--is-inside-work-tree") == "true"
    assert not (root / ".git/FETCH_HEAD").exists()


def test_active_source_and_disabled_private_configuration(settings, monkeypatch):
    from agent_harness import startup_notice as host
    from agent_harness.update_notification import Window
    root = settings.root
    monkeypatch.setenv("AGENT_LAB_LAUNCH_ID", "1-2-3-4")
    monkeypatch.setattr(host, "PROGRAM", root / ".harness" / "b" / ("a" * 16))
    monkeypatch.setattr(host, "__version__", "3.01")
    monkeypatch.setattr(host, "EDITION", 2)
    settings.models["demo"].provider = "openai_compatible"
    settings.models["demo"].endpoint = "https://example.org/v1"
    (root / "config").mkdir()
    (root / "config/update-notifications.yaml").write_text(json.dumps({
        "zip": {"directory": str(root), "prefix": "app-win64"}}), encoding="utf-8")
    (root / "app-win64-v3.01-r2.zip").touch()
    assert host.read(Window(5), settings).status == "unchanged"
    (root / "app-win64-v3.01-r3.zip").touch()
    assert host.read(Window(5), settings).status == "new"
    monkeypatch.setenv("AGENT_LAB_DISABLE_UPDATE_CHECK", "1")
    assert host.read(Window(5), settings).status == "suppressed"


def test_failed_reader_and_disposed_worker_never_publish(tmp_path):
    from agent_harness.update_notification import StartupCheck, Result
    async def exercise():
        broken = StartupCheck()
        broken.start(lambda _: 1 / 0)
        assert await broken.claim() is None
        assert broken.status == "unavailable"
        broken.close()
        started = tmp_path / "started"
        leaked = tmp_path / "leaked"
        script = ("import pathlib,time,sys; pathlib.Path(sys.argv[1]).touch(); "
                  "time.sleep(0.6); pathlib.Path(sys.argv[2]).touch()")
        stopped = StartupCheck()
        def work(window):
            window.run([sys.executable, "-c", script, str(started), str(leaked)])
            return Result("zip", "new", "late")
        stopped.start(work)
        async with asyncio.timeout(3):
            while not started.exists():
                await asyncio.sleep(.02)
        stopped.close()
        await asyncio.sleep(.75)
        assert not leaked.exists()
        assert await stopped.claim() is None
    asyncio.run(exercise())
