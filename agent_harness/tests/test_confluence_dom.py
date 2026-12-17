"""Offline, rendered Confluence article fixtures for the Playwright browser driver."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from agent_harness.browser_atlassian import read_atlassian
from agent_harness.errors import HarnessError
from agent_harness.operational_browser import OperationalBrowser


SITE = "https://example.invalid"
PAGE = SITE + "/wiki/spaces/OPS/pages/218/Release"


@asynccontextmanager
async def rendered_edge():
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as engine:
        try:
            edge = await engine.chromium.launch(channel="msedge", headless=True)
        except playwright.Error as exc:
            if "distribution 'msedge' is not found" in str(exc):
                pytest.skip("The browser fixture requires the installed Edge channel.")
            raise
        try:
            yield edge
        finally:
            await edge.close()


@pytest.fixture(scope="module")
def render():
    """Reuse one Edge process, with a fresh isolated browser context per test."""
    with asyncio.Runner() as runner:
        browser = rendered_edge()
        edge = runner.run(browser.__aenter__())

        async def check(scenario):
            async with await edge.new_context() as context:
                page = await context.new_page()
                await page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<main></main>"))
                await page.goto(PAGE)
                await scenario(page)

        try:
            yield lambda scenario: runner.run(check(scenario))
        finally:
            runner.run(browser.__aexit__(None, None, None))


def test_rendered_confluence_body_preserves_structure_and_reports_unread_content(render, tmp_path):
    async def scenario(page):
        await page.set_content("""
            <nav>Private menu</nav>
            <main><h1>Release guide<span aria-hidden="true">Private title</span></h1><article>
                <aside>Private shortcut</aside>
                <h2>Ownership</h2><p>The duty <b>lead</b> confirms.</p>
                <table><tr><th>Queue</th><th>Code</th></tr><tr><td><p>Coverage</p></td><td>27</td></tr></table>
                <h2>Recovery</h2><ul><li>Call standby.</li><li>Log the decision.</li></ul>
                <span hidden>Private draft</span><div style="opacity:0">Private copy</div>
                <div contenteditable>Private editor</div><form>Private field<input value="Private"></form>
                <details><summary>Open notes</summary>Private notes</details>
                <iframe srcdoc="Private frame"></iframe><canvas></canvas>
                <button aria-expanded="false" onclick="window.clicked=true">Private button</button>
                <a href="/wiki/spaces/OPS/pages/220/Contact?token=Private#private">Contacts
                    <span aria-hidden="true">Private label</span></a>
                <p>See https://example.invalid/wiki/spaces/OPS/pages/220/Contact?token=Private#private</p>
                <a href="/pages/viewpage.action?ticket=Private&pageId=221">Steps</a>
                <a href="https://other.invalid/wiki/spaces/OPS/pages/987">External</a>
                <a href="/account">Account</a>
            </article><footer>Private footer</footer></main>
        """)
        browser = OperationalBrowser("fixture", tmp_path, PAGE)
        browser.page, browser.context, browser.manual = page, page.context, False
        view = await browser.observe()
        article = view["confluence_page"]
        assert article["title"] == "Release guide"
        assert "Ownership\nThe duty lead confirms." in article["text"]
        assert "Queue | Code" in article["text"] and "Coverage | 27" in article["text"]
        assert "Recovery\nCall standby.\nLog the decision." in article["text"]
        assert "private" not in str(view).lower()
        assert {item["url"] for item in article["links"]} == {
            SITE + "/wiki/spaces/OPS/pages/220/Contact", SITE + "/pages/viewpage.action?pageId=221"}
        assert article["partial"] and len(article["gaps"]) >= 2
        assert not await page.evaluate("Boolean(window.clicked)")

    render(scenario)


def test_long_rendered_article_loads_and_continues_beyond_the_first_observation(render, tmp_path):
    async def scenario(page):
        await page.set_content("""
            <h1>Checklist</h1>
            <div id="main-content" aria-busy="true"><p>Loading...</p></div>
            <script>setTimeout(() => {
                const body = document.getElementById("main-content")
                body.innerHTML = "<p>Start</p><p>" + "A".repeat(18000) + "</p><h2>Closing</h2><p>Verify item 82.</p>"
                body.removeAttribute("aria-busy")
            }, 350)</script>
        """)
        browser = OperationalBrowser("fixture", tmp_path, PAGE)
        browser.page, browser.context, browser.manual = page, page.context, False
        article = (await browser.observe())["confluence_page"]
        assert article["cursor"] == 0 and article["next_cursor"]
        observed = article["text"]
        while (cursor := article["next_cursor"]) is not None:
            assert cursor > article["cursor"]
            article = (await browser.observe(cursor=cursor))["confluence_page"]
            assert article["cursor"] == cursor and not article["partial"]
            observed += article["text"]
        assert observed == "Start\n" + "A" * 18000 + "\n## Closing\nVerify item 82."
        await page.locator("p").first.evaluate("p => p.textContent = 'Revision 2'")
        with pytest.raises(HarnessError, match="changed"):
            await browser.observe(cursor=article["cursor"])
        await page.locator("p").first.evaluate("p => p.textContent = 'Long text'.repeat(32000)")
        truncated = (await browser.observe())["confluence_page"]
        assert truncated["partial"] and any("limit" in gap for gap in truncated["gaps"])
        await page.evaluate("history.replaceState(null, '', '/wiki/spaces/OPS/pages/999/Other')")
        with pytest.raises(HarnessError, match="match"):
            await browser.observe()

    render(scenario)


def test_no_article_from_navigation_sign_in_access_denial_or_page_switch(render):
    async def scenario(page):
        for html in ("<h1>Guide</h1><nav>Index</nav><a href='/'>Home</a>",
                     "<h1>Sign in</h1><p>Welcome back.</p><input type=password>",
                     "<h1>Guide</h1><p>Loading...</p>"):
            await page.set_content(f"<main>{html}</main>")
            assert "confluence_page" not in await read_atlassian(page, "", None, wait=False)
        await page.set_content("<main><h1>Guide</h1><canvas></canvas></main>")
        image_only = await read_atlassian(page, "", None, wait=False)
        assert image_only["gaps"] and "confluence_page" not in image_only
        await page.set_content("<main><h1>Contents</h1><a href='/wiki/spaces/OPS/pages/222/More'>More</a></main>")
        index = await read_atlassian(page, "", None, wait=False)
        assert "confluence_page" not in index and index["confluence_index"]["links"][0]["title"] == "More"
        await page.set_content("<main><h1>Access denied</h1><p>Ask the owner.</p></main>")
        with pytest.raises(HarnessError) as denied:
            await read_atlassian(page, "", None, wait=False)
        assert denied.value.code == "browser_access_denied"

        async def switch_page():
            await page.evaluate("history.replaceState(null, '', '/wiki/spaces/OPS/pages/999/Other')")

        await page.set_content("<main><h1>Guide</h1><p>Wrong page.</p></main>")
        with pytest.raises(HarnessError, match="changed"):
            await read_atlassian(page, "", None, wait=False, guard=switch_page)

        async def switch_legacy_page():
            await page.evaluate("history.replaceState(null, '', '?pageId=219')")

        await page.evaluate("history.replaceState(null, '', '/pages/viewpage.action?pageId=218')")
        with pytest.raises(HarnessError, match="changed"):
            await read_atlassian(page, "", None, wait=False, guard=switch_legacy_page)

    render(scenario)


def test_confluence_redirects_and_legacy_links_stay_on_the_approved_item(render, tmp_path):
    async def scenario(page):
        legacy = SITE + "/pages/viewpage.action?pageId=218&ticket=Private"
        short = SITE + "/wiki/x/test"
        html = "<main><h1>Release</h1><p>Use the duty roster.</p></main>"

        async def serve(route):
            redirect = f"<script>history.replaceState(null, '', '{PAGE}')</script>" if route.request.url == short else ""
            await route.fulfill(content_type="text/html", body=html + redirect)

        await page.route("**/*", serve)
        for entry in (short, legacy):
            browser = OperationalBrowser("fixture", tmp_path, entry)
            browser.page, browser.context = page, page.context
            await browser.navigate_entry(for_agent=True)
            view = await browser.observe()
            assert view["confluence_page"]["text"] == "Use the duty roster."
            assert view["url"] == (PAGE if entry == short else legacy.split("&")[0])
            assert "Private" not in str(view)
            await page.goto(PAGE)
            assert (await browser.observe())["confluence_page"]["text"] == "Use the duty roster."
            await page.goto(legacy.replace("218", "219"))
            with pytest.raises(HarnessError, match="match"):
                await browser.observe()

    render(scenario)
