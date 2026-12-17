"""Offline Edge checks must stop before a Windows handoff can touch the work profile."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("playwright.async_api")
from scripts import check_confluence_edge as smoke


@pytest.mark.parametrize("python_status,edge_status", [(True, False), (None, False), (False, True), (False, None)])
def test_unsafe_session_stops_before_creating_a_browser(monkeypatch, python_status, edge_status):
    browser = Mock()
    monkeypatch.setattr(smoke.sys, "platform", "win32")
    monkeypatch.setattr(smoke.work_edge, "find_edge", lambda: "msedge")
    monkeypatch.setattr(smoke.work_edge, "edge_windows", lambda _: {(42, 12345)})
    monkeypatch.setattr(smoke, "elevated", lambda pid: python_status if pid == smoke.os.getpid() else edge_status)
    monkeypatch.setattr(smoke, "async_playwright", browser)
    with pytest.raises(SystemExit, match="BLOCKED"):
        asyncio.run(smoke.main(False, False))
    browser.assert_not_called()


def test_no_external_or_unregistered_tab():
    ctx = AsyncMock()
    for url in ("https://other.invalid/", smoke.URL + "?redirect=test", smoke.OTHER):
        with pytest.raises(RuntimeError, match="BLOCKED"):
            asyncio.run(smoke.open_fixture_tab(ctx, url))
    ctx.new_page.assert_not_called()


@pytest.mark.parametrize("url", [smoke.URL, smoke.LOGIN, smoke.JIRA, smoke.TARGET])
def test_tab_stays_in_context_and_requires_an_exact_response(url):
    ctx = AsyncMock()
    tab = ctx.new_page.return_value
    tab.url = url
    tab.goto.return_value = Mock(status=200)
    asyncio.run(smoke.open_fixture_tab(ctx, url))
    tab.goto.assert_awaited_once_with(url, wait_until="domcontentloaded")
    tab.bring_to_front.assert_awaited_once()
    tab.url = smoke.OTHER
    with pytest.raises(RuntimeError, match="BLOCKED"):
        asyncio.run(smoke.open_fixture_tab(ctx, url))
    tab.bring_to_front.assert_awaited_once()
