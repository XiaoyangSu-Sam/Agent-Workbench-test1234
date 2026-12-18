"""Work-profile selection, redirect confirmation, and Windows article evidence."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_harness import work_edge
from agent_harness.browser_targets import confluence_id, confluence_landing, is_confluence, is_short_link
from agent_harness.errors import HarnessError
from agent_harness.work_edge import WorkEdgeBrowser, work_edge_evidence


SITE = "https://confluence.example.invalid"
PAGE = SITE + "/wiki/spaces/OPS/pages/42/SSO"
OTHER = PAGE.replace("/42/", "/43/")
TINY = SITE + "/x/abcd"
LEGACY = SITE + "/display/OPS/SSO"


def test_article_identifiers_and_tab_launch():
    assert is_confluence(TINY) and is_confluence(LEGACY)
    assert is_short_link(SITE + "/confluence/x/tiny") and not is_short_link(SITE + "/display/x/Name")
    assert confluence_landing(LEGACY, PAGE)
    home = SITE + "/wiki/spaces/OPS/overview"
    assert is_confluence(home) and confluence_landing(SITE + "/display/OPS", home)
    assert not confluence_landing(home, PAGE) and not confluence_landing(home, SITE + "/display/Different")
    assert not confluence_landing(PAGE, OTHER)
    assert not confluence_id(SITE + "/pages/viewpage.action?pageId=42&pageId=")
    assert not is_confluence(SITE + "/dashboard")
    args = work_edge.edge_window_args("msedge", PAGE, "Profile 2", tab=True)
    assert args == ["msedge", "--profile-directory=Profile 2", PAGE]


def test_article_evidence_contains_only_scoped_links_and_sanitized_text():
    title = {"kind": "heading", "name": "Overview", "level": 1}
    link = {"kind": "link", "name": "Related", "url": OTHER + "?token=private"}
    view = {"url": PAGE, "rows": [title, link]}
    outline = work_edge_evidence(view, None)
    assert "confluence_page" not in outline and outline["confluence_index"]["links"][0]["url"] == OTHER
    view["rows"].extend([
        {"kind": "heading", "name": "Steps", "level": 2},
        {"kind": "table_row", "name": "West | 71"},
        {"kind": "list_item", "name": "- Review the report"},
        {"kind": "text", "name": "Read " + SITE + "/pages/viewpage.action?ticket=private&pageId=8#private"},
        {"kind": "link", "url": "https://unrelated.invalid/display/OPS/Page", "name": "External"},
    ])
    view["gaps"] = ["Collapsed content was not opened."]
    body = work_edge_evidence(view, None)["confluence_page"]
    assert body["partial"] and "West | 71" in body["text"] and "?pageId=8" in body["text"]
    assert "private" not in str(body) and body["links"] == [{"title": "Related", "url": OTHER}]
    assert "Review the report" in work_edge_evidence(view, "Steps")["section"]["passage"]


@pytest.mark.parametrize(("name", "code"), [
    ("You need access", "browser_access_denied"), ("您没有权限访问此页面", "browser_access_denied"),
    ("Not Permitted", "browser_access_denied"), ("Restricted page", "browser_access_denied"),
    ("Page not found", "browser_item_not_found"), ("页面不存在", "browser_item_not_found"),
])
def test_access_interstitials_are_not_article_body(name, code):
    with pytest.raises(HarnessError) as error:
        work_edge_evidence({"url": PAGE, "rows": [{"kind": "heading", "name": name},
                                                 {"kind": "text", "name": SITE + "/?ticket=private"}]}, None)
    assert error.value.code == code and "private" not in error.value.message


@pytest.fixture
def fake_edge(monkeypatch):
    launches = []
    monkeypatch.setattr(work_edge, "find_edge", lambda: "msedge")
    monkeypatch.setattr(work_edge, "edge_windows", lambda _: {(112, 7)})
    monkeypatch.setattr(work_edge, "window_process", lambda _: 7)
    monkeypatch.setattr(work_edge, "elevated", lambda pid: False)  # Synthetic PID, no actual browser.
    monkeypatch.setattr(work_edge.subprocess, "Popen", lambda args, **kwargs: launches.append(args))
    return launches


def test_control_drift_is_distinct_from_sign_in(tmp_path, fake_edge):
    async def run():
        browser = WorkEdgeBrowser("fixture", tmp_path, PAGE)
        browser._probe = AsyncMock(return_value={"target":True, "url":PAGE})
        await browser.open(for_agent=True)
        browser._probe.return_value = {"target":False, "other_site":False, "sign_in":False}
        with pytest.raises(HarnessError) as error:
            await browser.work_control({"action":"inspect","after":"menu"})
        assert error.value.code == "browser_target_lost"
        assert browser.manual and "sign" not in str(error.value).lower()
    asyncio.run(run())


def test_reuse_same_tab_and_stop_on_switch(tmp_path, fake_edge):
    async def run():
        browser = WorkEdgeBrowser("fixture", tmp_path, PAGE)
        browser._probe = AsyncMock(return_value={"target": True, "url": PAGE})
        await browser.open(for_agent=True)
        assert not fake_edge and browser.status()["attachment"] == "existing_tab"
        assert not browser.manual and browser.entry_landing_url == PAGE
        browser._probe.return_value = {"target": False, "other_site": False}
        with pytest.raises(HarnessError, match="Select the requested") as error:
            await browser.observe()
        assert error.value.code == "browser_target_lost"
        assert browser.manual
        await browser.close()
        assert browser.status()["state"] == "closed" and not fake_edge
    asyncio.run(run())


def test_vision_rechecks_article_text_while_allowing_ocr_to_differ(tmp_path, fake_edge):
    async def run():
        browser = WorkEdgeBrowser("fixture", tmp_path, PAGE, image_ocr=True)
        initial = {"target": True, "url": PAGE, "title": "Guide",
                   "rows": [{"kind": "text", "name": "Original content"}, {"kind": "ocr", "name": "Step one"}]}
        browser._probe = AsyncMock(return_value=initial)
        await browser.open(for_agent=True)
        await browser.observe()
        capture = {**initial, "vision_tiles": ["fixture"], "rows": [
            initial["rows"][0], {"kind": "image", "name": "Graph"}]}
        browser._probe.return_value = capture
        assert (await browser.capture_vision())["vision_tiles"] == ["fixture"]
        browser._probe.return_value = {**capture, "rows": [{"kind": "text", "name": "Changed content"}]}
        with pytest.raises(HarnessError, match="changed"):
            await browser.capture_vision()
        await browser.close()
    asyncio.run(run())


def test_sign_in_failure_heading_pauses_the_read(tmp_path, fake_edge):
    async def run():
        browser = WorkEdgeBrowser("fixture", tmp_path, PAGE)
        browser._probe = AsyncMock(return_value={"target": True, "url": PAGE,
                                                 "rows": [{"kind": "heading", "name": "SSO login failed"},
                                                          {"kind": "text", "name": "Try again."}]})
        await browser.open(for_agent=True)
        with pytest.raises(HarnessError, match="sign-in failure"):
            await browser.observe()
        assert browser.manual
        await browser.close()
    asyncio.run(run())


def test_work_profile_does_not_silently_attach_to_a_preexisting_same_url(tmp_path, fake_edge):
    async def run():
        browser = WorkEdgeBrowser("fixture", tmp_path, PAGE, "Profile 2")
        browser._probe = AsyncMock(return_value={"target": True, "url": PAGE})
        await browser.open(for_agent=True)
        assert fake_edge == [["msedge", "--profile-directory=Profile 2", PAGE]]
        assert browser.manual and "profile" in browser.manual_reason
        await browser.resume()
        assert not browser.manual
        await browser.close()
    asyncio.run(run())


def test_short_redirect_is_not_approved_by_the_background_status_probe(tmp_path, fake_edge):
    async def run():
        browser = WorkEdgeBrowser("fixture", tmp_path, TINY)
        async def probe(*, read=False):
            assert not read
            return {"target": True, "url": browser.visible_url}
        browser._probe = probe
        browser.visible_url = PAGE
        await browser.open(for_agent=True)
        assert browser.manual and not browser.entry_landing_url
        browser.visible_url = OTHER
        await browser.page_blocker()
        with pytest.raises(HarnessError, match="Confirm"):
            await browser.resume()
        assert not browser.entry_landing_url
        await browser.resume()
        assert browser.entry_landing_url == OTHER and not browser.manual
        await browser.close()
    asyncio.run(run())
