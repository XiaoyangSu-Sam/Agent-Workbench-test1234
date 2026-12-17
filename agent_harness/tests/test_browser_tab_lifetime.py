"""Tab ownership and safe release on an existing desktop."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_harness import work_edge
from agent_harness.operational_browser import OperationalBrowser, OperationalBrowsers


URL = "https://example.invalid/wiki/spaces/DEMO/pages/21/Test"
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
