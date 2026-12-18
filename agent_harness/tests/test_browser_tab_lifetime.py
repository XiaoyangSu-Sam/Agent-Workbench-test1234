"""Tab ownership and safe release on an existing desktop."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_harness import work_edge
from agent_harness.operational_browser import OperationalBrowser, OperationalBrowsers


URL = "https://example.invalid/wiki/spaces/DEMO/pages/21/Test"
MARKER = "012345abcdef"
BEFORE = {"ids": ["a", "b"], "active": "b"}
AFTER = {"ids": ["a", "b", "new"], "active": "new", "document": "doc", "address": "link"}


@pytest.mark.parametrize("change", [
    {"ids": ["b", "new"]}, {"ids": ["a", "b", "new", "other"]},
    {"ids": ["a", "b", "new"], "active": "a"}, {"ids": ["a", "b", "b"]},
    {"document": None}, {"address": ""}, {"active": None},
])
def test_ambiguous_ownership_never_qualifies(change):
    assert work_edge._new_tab_proof(BEFORE, {**AFTER, **change}) is None
    assert work_edge._new_tab_proof({}, AFTER) is None


def owned(tmp_path, monkeypatch):
    monkeypatch.setattr(work_edge, "find_edge", lambda: "msedge")
    b = work_edge.WorkEdgeBrowser("s", tmp_path, URL)
    b.window, b.attachment, b.manual = (42, 12), "profile_link", False
    b.entry_landing_url = URL
    b._task_tab = b.window, work_edge._new_tab_proof(BEFORE, AFTER)
    b._probe = AsyncMock(return_value={"invoked": True})
    return b


def test_only_a_paired_active_workbench_can_request_attention(tmp_path, monkeypatch):
    async def scenario():
        b = owned(tmp_path, monkeypatch)
        b.visible_url = URL
        assert not await b.return_for_review()
        b.attachment = "workbench_tab"
        assert not await b.return_for_review()
        b._tab_pair = {"source":"a", "task":"new", "workbench":"verified"}
        b.manual = True
        assert not await b.return_for_review()
        b.manual = False
        b.visible_url = URL + "Other"
        assert not await b.return_for_review()
        b._probe.assert_not_called()
        b.visible_url = URL
        b._probe.return_value = {"review":True}
        assert await b.return_for_review()
        b._probe.assert_awaited_once_with(review=True)
        assert not b.manual and b._task_tab
    asyncio.run(scenario())


@pytest.mark.parametrize("key,value", [
    ("window", (42, 13)), ("attachment", "existing_tab"), ("manual", True), ("control_epoch", 1),
    ("submission_pending", True), ("pausing", True), ("text_checkpoint", {"cursor": 10}),
    ("vision_checkpoint", {"start": 3}), ("visible_url", URL + "/different"),
])
def test_changed_session_releases_without_close_attempt(tmp_path, monkeypatch, key, value):
    b = owned(tmp_path, monkeypatch)
    setattr(b, key, value)
    assert not asyncio.run(b.finish_task_tab())
    b._probe.assert_not_awaited()


def test_task_end_is_exact_session_and_single_use(tmp_path, monkeypatch):
    async def scenario():
        service = OperationalBrowsers()
        b = owned(tmp_path, monkeypatch)
        replacement = service.active = owned(tmp_path, monkeypatch)
        await service.finish_read(b)
        await service.stop("different")
        replacement._probe.assert_not_awaited()
        b._probe.assert_not_awaited()
        await service.finish_read(replacement)
        assert service.active is None and replacement.closed
        await service.stop("s")
        replacement._probe.assert_awaited_once_with(close_tab=work_edge._new_tab_proof(BEFORE, AFTER))
        b._probe.side_effect = OSError("unavailable")
        assert not await b.finish_task_tab()
        assert not await b.finish_task_tab()
        b._probe.assert_awaited_once()
    asyncio.run(scenario())


def test_takeover_and_form_actions_permanently_revoke_cleanup(tmp_path, monkeypatch):
    async def scenario():
        b = owned(tmp_path, monkeypatch)
        monkeypatch.setattr(work_edge, "window_process", lambda hwnd: 12)
        await b.takeover()
        assert b._task_tab is None
        b = owned(tmp_path, monkeypatch)
        b._probe.side_effect = OSError("unknown write result")
        with pytest.raises(OSError):
            await b.work_control({"action": "fill"})
        assert b._task_tab is None
    asyncio.run(scenario())


def test_managed_resume_and_release_keep_other_tabs(tmp_path):
    async def scenario():
        b = OperationalBrowser("s", tmp_path, URL)
        target = b.page = b._owned_page = SimpleNamespace(close=AsyncMock(), is_closed=Mock(return_value=False),
                                                         bring_to_front=AsyncMock(), url=URL)
        user = SimpleNamespace(close=AsyncMock())
        b.context = b._owned_context = SimpleNamespace(pages=[target, user])
        b.check_scope, b.stack.aclose = AsyncMock(), AsyncMock()
        assert (await b.resume())["state"] == "agent"
        target.bring_to_front.assert_awaited_once()
        user.close.assert_not_awaited()
        await b.close()
        target.close.assert_awaited_once_with(run_before_unload=True)
        b.stack.aclose.assert_not_awaited()
        user.close.assert_not_awaited()
        b.context.pages.clear()
        await b.deferred_cleanup
        b.stack.aclose.assert_awaited_once()
    asyncio.run(scenario())


def test_borrowed_context_is_never_torn_down(tmp_path):
    async def scenario():
        b = OperationalBrowser("s", tmp_path, URL)
        b.context, b.page, b.stack.aclose = Mock(), Mock(), AsyncMock()
        await b.close()
        b.stack.aclose.assert_not_awaited()
        b.context.close.assert_not_called()
        b.page.close.assert_not_called()
    asyncio.run(scenario())


@pytest.mark.parametrize("prior", [["workbench"], ["draft", "workbench", "notes"]])
def test_workbench_opens_in_approving_window_only(monkeypatch, tmp_path, prior):
    async def scenario():
        b = owned(tmp_path, monkeypatch)
        b.entry_landing_url = ""
        selected, unrelated = (42, 12), (43, 13)
        monkeypatch.setattr(work_edge, "edge_windows", lambda _: {selected, unrelated})
        monkeypatch.setattr(work_edge, "preferred_window", lambda windows: None)
        monkeypatch.setattr(work_edge, "window_process", lambda hwnd: 12 if hwnd == 42 else 13)
        # The service and unrelated window cannot launch a new Edge process.
        monkeypatch.setattr(work_edge, "elevated", lambda pid: {12: False, 13: None}.get(pid, True))
        monkeypatch.setattr(work_edge.subprocess, "Popen", Mock(side_effect=AssertionError("external launch")))
        reply = asyncio.get_running_loop().create_future()
        b.workbench_tab = (reply, MARKER)
        monkeypatch.setattr(work_edge, "_approving_window", lambda windows, marker: (42, 12) if marker == MARKER else None)
        async def view(**options):
            assert b.window == selected
            if not reply.done():
                return {"tabs": {"ids":prior, "active":"workbench", "workbench":"sourceDoc"}}
            return {"url":URL, "target":True, "tabs":{**AFTER, "ids":[*prior, "new"]}}
        b._probe = view
        await b.open(for_agent=True)
        assert reply.result() == URL and not b.manual
        assert b.attachment == "workbench_tab" and b.window == selected
        assert b._task_tab[1]["prior"] == prior
        assert b._tab_pair == {"source":"workbench", "workbench":"sourceDoc", "task":"new"}
    asyncio.run(scenario())


@pytest.mark.parametrize("state", [None, True])
def test_unverified_receiving_window_never_launches_or_reads(monkeypatch, tmp_path, state):
    async def scenario():
        b = owned(tmp_path, monkeypatch)
        monkeypatch.setattr(work_edge, "edge_windows", lambda _: {(42, 12)})
        monkeypatch.setattr(work_edge, "elevated", lambda pid: state)
        monkeypatch.setattr(work_edge.subprocess, "Popen", Mock(side_effect=AssertionError("external launch")))
        reply = asyncio.get_running_loop().create_future()
        b.workbench_tab = (reply, MARKER)
        monkeypatch.setattr(work_edge, "_approving_window", lambda windows, marker: (42, 12) if marker == MARKER else None)
        await b.open(for_agent=True)
        assert b.manual and "Edge" in b.manual_reason and not b._task_tab
        assert not reply.done() or reply.result() is None
        b._probe.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize("accepted,clicked", [(False, True), (True, False), (True, True)])
def test_only_a_live_accepted_click_can_reserve_a_tab(accepted, clicked):
    from agent_harness.errors import HarnessError
    from agent_harness.runtime.manager import PendingApproval, RunManager

    async def scenario():
        future = asyncio.get_running_loop().create_future()
        reserve = Mock()
        item = PendingApproval("id", future, "browser_action", "session", False, None, reserve)
        manager = SimpleNamespace(approvals={"run": item}, teams=Mock(), store=Mock())
        with pytest.raises(HarnessError):
            RunManager.decide(manager, "run", "wrong", True, workbench_tab=MARKER)
        assert not future.done() and not reserve.called
        result = RunManager.decide(manager, "run", "id", accepted, workbench_tab=MARKER if clicked else "")
        assert future.result() is accepted
        assert result is (reserve.return_value if accepted and clicked else None)
        with pytest.raises(HarnessError):
            RunManager.decide(manager, "run", "id", True, workbench_tab=MARKER)
        assert reserve.call_count == int(accepted and clicked)
    asyncio.run(scenario())


def test_approval_cannot_redirect_another_profile_or_isolated_page(tmp_path):
    from agent_harness.operational_browser import register_computer_open

    async def scenario():
        browsers = OperationalBrowsers()
        browsers.uses_work_edge = lambda url: url.startswith(URL)
        browsers.open = AsyncMock(return_value={})
        entry = register_computer_open(lambda *args: {"schema": {}, "open": args[4]}, browsers,
                                       SimpleNamespace(configured=lambda: {}), "s", tmp_path)
        reserve = entry["reserve_tab"]
        for args in ({"url": "https://example.invalid/ordinary"}, {"app": "demo"},
                     {"url": URL + "?extra=1"}, {"url": URL, "browser_python": "other"}):
            assert reserve(args, MARKER) is None
        browsers.work_edge_profile = "Profile 2"
        assert reserve({"url": URL}, MARKER) is None
        browsers.work_edge_profile = ""
        reply = reserve({"url": URL}, MARKER)
        await entry["open"](url=URL)
        assert browsers.open.await_args.kwargs["workbench_tab"] == (reply, MARKER)
        assert reply.done() and reply.result() is None
        await entry["open"](url=URL)
        assert "workbench_tab" not in browsers.open.await_args.kwargs
    asyncio.run(scenario())


def test_expired_click_cannot_fall_back_to_an_external_launch(tmp_path, monkeypatch):
    async def scenario():
        b = owned(tmp_path, monkeypatch)
        monkeypatch.setattr(work_edge, "edge_windows", lambda _: {(42, 12)})
        monkeypatch.setattr(work_edge, "elevated", lambda _: False)
        b._launch_link = AsyncMock(side_effect=AssertionError("second launch"))
        b._probe = AsyncMock(return_value={"tabs": {**BEFORE, "workbench": "source"}})
        monkeypatch.setattr(work_edge, "_approving_window", lambda windows, marker: (42, 12))
        b.workbench_tab = (asyncio.get_running_loop().create_future(), MARKER)
        b.workbench_tab[0].cancel()
        await b.open(for_agent=True)
        assert b.manual and "expired" in b.manual_reason and not b._task_tab
        b._launch_link.assert_not_awaited()
    asyncio.run(scenario())
