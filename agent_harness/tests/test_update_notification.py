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


def test_portable_controller_handles_absence_and_rejects_late_actions(tmp_path):
    from agent_harness import update_notification as core
    assert hasattr(core, "UpdateChecks")
    calls = []

    def read(window):
        calls.append(window.seconds)
        return core.compare_pr("a" * 40 + "\trefs/pull/12/head", tmp_path, "sample", ORIGIN, 10)

    async def exercise():
        off = core.UpdateChecks("git", read, enabled=False)
        assert (await off.status(wait=True))["reason"] == "disabled"
        assert (await off.recheck())["reason"] == "disabled"
        assert calls == []
        off.close()
        session = core.UpdateChecks("git", read)
        assert (await session.status(wait=True))["status"] == "new"
        assert not (await session.claim(1, busy=True))["pulse"]
        assert (await session.claim(1))["url"].endswith("/pull/12")
        assert session.dismiss(1)
        assert not await session.viewed(1)
        assert (await session.status())["dismissed"]
        await session.recheck()
        assert (await session.status(wait=True))["status"] == "new"
        assert (await session.claim(2))["pulse"]
        assert not await session.viewed(1)
        assert not list(tmp_path.glob("*.json"))
        assert await session.viewed(2)
        assert await session.viewed(2)
        await session.recheck()
        assert (await session.status(wait=True))["status"] == "unchanged"
        session.close()
        await session.recheck()
        assert calls == [20, 20, 20]
        assert (await session.status())["reason"] == "disabled"
    asyncio.run(exercise())


def test_source_diagnostics_are_actionable_without_private_values(tmp_path):
    from agent_harness.update_notification import Window
    from agent_harness.update_notification.readers import git_check, zip_check
    (tmp_path / ".git").mkdir()

    class LocalOnly(Window):
        def run(self, args, **kwargs):
            assert "ls-remote" not in args
            return str(tmp_path) if "rev-parse" in args else ORIGIN

    w = LocalOnly(20)
    mismatch = git_check(w, tmp_path, tmp_path, "desktop", ORIGIN.removesuffix(".git"))
    assert mismatch.reason == "origin_suffix_mismatch" and not mismatch.url
    assert set(w.timings()) == {"git_root", "git_origin"}
    for folder, reason in ((FOLDER + "?share=private", "folder_required"), (FOLDER, "sdk_required")):
        result = zip_check(Window(5), tmp_path, "desktop", "1.2", None, prefix="desk",
                           folder=folder, webview2_sdk=str(tmp_path / "missing"))
        assert result.reason == reason and not result.detail and not result.url


def test_timeout_reports_only_fixed_stage_durations():
    from agent_harness import update_notification as core
    assert hasattr(core.Window, "timings")
    done = threading.Event()

    def stalled(w):
        with w.stage("git_remote"):
            done.wait(2)
        return core.Result("git", "new", "late")

    async def exercise():
        checks = core.UpdateChecks("git", stalled)
        try:
            await asyncio.sleep(0.05)
            checks.current.close("timed_out")
            state = await checks.status(True)
            assert state["status"] == "timed_out" and state["timings_ms"]["git_remote"] >= 1
            assert not await checks.claim(1)
        finally:
            done.set()
            checks.close()
    asyncio.run(exercise())


@pytest.mark.parametrize("launch_id, provider, seconds", [("", "git", 20), ("bat", "zip", 5)])
def test_service_returns_one_authenticated_notice_without_blocking_health(
        settings, monkeypatch, launch_id, provider, seconds):
    from agent_harness import startup_notice as host
    from agent_harness.update_notification import Result
    monkeypatch.setenv("AGENT_LAB_LAUNCH_ID", launch_id)
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    entered, release = threading.Event(), threading.Event()
    calls = []
    notice = (Result("git", "new", "New pull request #7", ORIGIN + "/pull/7") if provider == "git"
              else Result("zip", "new", "v3.10", FOLDER))

    def delayed(window, settings, channel):
        calls.append(channel)
        entered.set()
        assert release.wait(3)
        return notice

    monkeypatch.setattr(host, "read", delayed)
    app = create_app(settings.root)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert entered.wait(1)
        assert client.get("/health").json()["status"] == "ok"
        assert client.post(PATH).status_code == 403
        assert client.post(PATH + "/recheck").status_code == 403
        assert client.get(PATH + "/status?wait=true").status_code == 403
        client.headers["x-harness-token"] = app.state.token
        pending = client.get(PATH + "/status").json()
        assert pending["status"] == "checking" and pending["provider"] == provider
        assert client.post(PATH + "/recheck").json() == pending
        assert client.post(PATH + "/recheck", headers={"origin": "https://other.example.org"}).status_code == 403
        assert client.post(PATH, headers={"origin": "https://other.example.org"}).status_code == 403
        release.set()
        assert app.state.update_checks.current.seconds == seconds
        assert client.get(PATH + "/status?wait=true").json()["status"] == "new"
        assert client.post(PATH).json()["detail"] == notice.detail
        assert client.post(PATH).json() == {}
        state = client.get(PATH + "/status").json()
        assert state["status"] == "new" and state["provider"] == provider
        assert state["complete"] is True and state["elapsed_ms"] >= 0
        assert set(state) == {"status", "provider", "complete", "elapsed_ms", "check_id"}
        assert client.post(PATH + "?check_id=1").json()["pulse"] is False
        assert calls == [provider]
        # Reuse the original route and deadline, even after the launch environment changes.
        monkeypatch.setenv("AGENT_LAB_LAUNCH_ID", "" if launch_id else "bat")
        release.clear()
        assert client.post(PATH + "/recheck").json()["check_id"] == 2
        assert client.post(PATH + "/recheck").json()["check_id"] == 2
        assert client.get("/health").status_code == 200
        assert app.state.update_checks.current.seconds == seconds
        release.set()
        assert client.get(PATH + "/status?wait=true").json()["status"] == "new"
        assert client.post(PATH + "?check_id=2").json()["pulse"] is True
        assert client.post(PATH + "?check_id=2").json()["pulse"] is False
        assert client.post(PATH + "/dismiss?check_id=2").json()["saved"]
        assert client.get(PATH + "/status").json()["dismissed"]
        assert calls == [provider, provider]


def test_recheck_timeout_recovery_and_stale_tab_cannot_acknowledge_new_pr(settings, monkeypatch):
    from agent_harness import startup_notice as host
    from agent_harness.update_notification import Result
    saved = []
    replies = iter([Result("git", "timed_out"),
                    Result("git", "new", "PR 8", ORIGIN + "/pull/8", lambda: saved.append(8)),
                    Result("git", "new", "PR 9", ORIGIN + "/pull/9", lambda: saved.append(9)),
                    Result("git", "unchanged")])
    monkeypatch.delenv("AGENT_LAB_LAUNCH_ID", raising=False)
    monkeypatch.setattr(host, "read", lambda *args: next(replies))
    app = create_app(settings.root)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.headers["x-harness-token"] = app.state.token
        def wait():
            return client.get(PATH + "/status?wait=true").json()

        assert wait()["status"] == "timed_out"
        for n in (2, 3):
            assert client.post(PATH + "/recheck").json()["check_id"] == n
            assert wait()["status"] == "new"
            assert client.post(PATH + f"?check_id={n}").json()["detail"] == f"PR {n + 6}"
        assert client.post(PATH + "?check_id=2").json()["stale"]
        for action in ("viewed", "dismiss"):
            assert not client.post(PATH + f"/{action}?check_id=2").json()["saved"]
        assert not client.post(PATH + "/viewed").json()["saved"]
        assert saved == []
        assert client.post(PATH + "/viewed?check_id=3").json()["saved"]
        assert saved == [9] and wait()["dismissed"]
        client.post(PATH + "/recheck")
        assert wait()["status"] == "unchanged" and not wait().get("dismissed")
        assert client.post(PATH + "?check_id=4").json() == {}


@pytest.mark.parametrize("bat, provider", [(False, "git"), (True, "zip")])
def test_private_settings_diagnostics(settings, monkeypatch, bat, provider):
    from agent_harness import startup_notice as host
    root = settings.root
    monkeypatch.setattr(host, "PROGRAM", root)
    monkeypatch.delenv("AGENT_LAB_DISABLE_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("AGENT_LAB_LAUNCH_ID", "fixture" if bat else "")
    (root / "config").mkdir(exist_ok=True)
    (root / "config/config.yaml").write_text("git: {}")
    (root / "config/update-notifications.yaml.example").write_text("git: {}")
    app = create_app(root)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        client.headers["x-harness-token"] = app.state.token
        state = client.get(PATH + "/status?wait=true").json()
        assert state["status"] == "suppressed" and state["reason"] == "missing_config"
        assert state["provider"] == provider and not state["complete"]
        assert client.get(PATH + "/status").json() == state
    from agent_harness.update_notification import Window
    settings.models["demo"].provider = "openai_compatible"
    settings.models["demo"].endpoint = "https://example.org/v1"
    config = root / "config/update-notifications.yaml"
    for text, reason in [("{}", "missing_section"), ("[bad", "invalid_config"),
                         ("null", "invalid_config"), (provider + ": wrong", "invalid_config"),
                         (provider + ": {other: private}", "invalid_config")]:
        config.write_text(text)
        result = host.read(Window(5), settings)
        assert result.reason == reason and result.provider == provider
        assert result.detail == result.url == ""
    monkeypatch.setenv("AGENT_LAB_DISABLE_UPDATE_CHECK", "1")
    assert host.read(Window(5), settings).reason == "disabled"


def test_slow_first_page_can_claim_a_completed_read_once():
    from agent_harness.update_notification import Result, StartupCheck

    async def run():
        service = StartupCheck(seconds=0.25)
        service.start(lambda _: Result("zip", "new", "v4.0"))
        await service.wait()
        await asyncio.sleep(0.3)
        assert not service.window.remaining()
        assert (await service.claim()).detail == "v4.0"
        assert await service.claim() is None
        service.close()
        stopped = StartupCheck()
        stopped.start(lambda _: Result("zip", "new", "v4.0"))
        await stopped.wait()
        stopped.close()
        assert await stopped.claim() is None

    asyncio.run(run())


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
    assert compare_zip(["other-v3.0.zip"], "tool", "1.0").reason == "no_matching_zip"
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
    assert compare_pr("", tmp_path, "test", ORIGIN).reason == "no_visible_prs"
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
