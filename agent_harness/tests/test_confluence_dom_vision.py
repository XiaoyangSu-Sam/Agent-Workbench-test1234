"""Synthetic HTTPS fixtures rendered in an isolated, offline Edge context."""
import base64

import pytest

from agent_harness import confluence_dom_vision as vision
from agent_harness.errors import HarnessError
from agent_harness.operational_browser import OperationalBrowser
from agent_harness.tests.test_confluence_dom import PAGE, render as render


def session(page, folder, entry=PAGE):
    browser = OperationalBrowser("fixture", folder, entry)
    browser.page, browser.context, browser.manual = page, page.context, False
    browser.entry_landing_url = page.url
    return browser


async def capture(browser):
    return await browser.capture_vision()


def test_approval_cannot_cross_an_article_edit_at_the_same_url(render, tmp_path):
    async def scenario(page):
        await page.set_content("<title>Guide</title><main><h1>Guide</h1><p>Original content</p></main>")
        browser = session(page, tmp_path)
        assert "confluence_page" in await browser.observe()
        await browser.verify_vision(PAGE)
        await page.locator("p").evaluate("p => p.textContent = 'Replacement content'")
        with pytest.raises(HarnessError, match="changed"):
            await browser.capture_vision()
    render(scenario)


# Check the actual rendered PNG in the synthetic browser, without a file or imaging dependency.
_INSPECT = """async tile => {
    const bytes = Uint8Array.from(atob(tile), value => value.charCodeAt(0));
    const bitmap = await createImageBitmap(new Blob([bytes], {type: 'image/png'}));
    const {width, height} = bitmap;
    const ctx = new OffscreenCanvas(width, height).getContext('2d');
    ctx.drawImage(bitmap, 0, 0);
    const data = ctx.getImageData(0, 0, width, height).data;
    let privatePixels = 0;
    for (let i = 0; i < data.length; i += 4)
        if (data[i] === 255 && data[i+1] === 0 && data[i+2] === 255) privatePixels++;
    const pixel = [...ctx.getImageData(60, 60, 1, 1).data].slice(0, 3);
    return {width, height, privatePixels, pixel};
}"""


def test_visual_read_crops_article_masks_controls_and_keeps_offscreen_charts(render, tmp_path, monkeypatch):
    async def scenario(page):
        await page.set_content("""
            <style>
              * {margin:0; border:0; padding:0;}
              article {margin-left:120px; width:600px; height:2500px; position:relative; background:lime;}
              nav,aside,form,input,iframe,textarea,[contenteditable] {background:magenta; width:350px; height:70px;}
              nav {position:fixed; inset:0; width:100%; height:100%; z-index:100;}
              canvas,table {position:absolute; left:0; top:1110px;}
              table {top:2210px; width:200px; height:120px; background:yellow;}
            </style>
            <nav>Private navigation</nav>
            <article><aside>Private sidebar</aside><form><input value="Private input"></form>
              <textarea>Private note</textarea><div contenteditable>Private draft</div>
              <iframe srcdoc="<body bgcolor=magenta>Private frame"></iframe>
              <canvas width=200 height=120></canvas><table><tr><td>42</td></tr></table>
            </article>
            <script>const ctx = document.querySelector('canvas').getContext('2d');
                    ctx.fillStyle='blue';ctx.fillRect(0,0,200,120)</script>
        """)
        browser = session(page, tmp_path)
        events, requests = [], []
        control, screenshot = browser.require_control, page.screenshot

        async def check():
            events.append("verified")
            await control()

        async def clip(**kwargs):
            assert kwargs["clip"] and not kwargs.get("path")
            events.append("captured")
            return await screenshot(**kwargs)

        monkeypatch.setattr(browser, "require_control", check)
        monkeypatch.setattr(page, "screenshot", clip)
        await page.evaluate("scrollTo(0, 250)")
        before = await page.evaluate("[scrollY, document.adoptedStyleSheets.length, document.body.innerHTML]")
        page.on("request", lambda request: requests.append(request.url))
        result = await capture(browser)
        assert not requests
        assert before == await page.evaluate("[scrollY, document.adoptedStyleSheets.length, document.body.innerHTML]")
        assert events[0] == events[-1] == "verified" and events.count("captured") == 3
        assert set(result) == {"vision_tiles", "vision_gaps"} and result["vision_gaps"]
        tiles = result["vision_tiles"]
        assert all(base64.b64decode(tile, validate=True).startswith(b"\x89PNG\r\n\x1a\n") for tile in tiles)
        samples = [await page.evaluate(_INSPECT, tile) for tile in tiles]
        assert all(sample["width"] == 600 and not sample["privatePixels"] for sample in samples)
        assert sum(sample["height"] for sample in samples) == 2500
        assert [sample["pixel"] for sample in samples] == [[0, 255, 0], [0, 0, 255], [255, 255, 0]]

    render(scenario)


def test_visual_read_refuses_unscoped_or_unsafe_documents_before_capture(render, tmp_path, monkeypatch):
    async def scenario(page):
        async def forbidden(**kwargs):
            pytest.fail("An unverified document reached screenshot capture.")

        monkeypatch.setattr(page, "screenshot", forbidden)
        article = "<article><p>Approved test article.</p></article>"
        for html in ("<p>Unknown boundary</p>", article * 2, article + "<dialog open>Private</dialog>",
                     article + "<h1>Sign in</h1>", "<article contenteditable><p>Draft</p></article>"):
            await page.set_content(html)
            result = await capture(session(page, tmp_path))
            assert not result["vision_tiles"] and result["vision_gaps"]
        await page.set_content(article + "<input type=password>")
        with pytest.raises(HarnessError):
            await capture(session(page, tmp_path))
        await page.set_content(article)
        for entry in (PAGE.replace("218", "219"), PAGE.replace("https://", "http://"),
                      PAGE.replace("example.invalid", "different.invalid")):
            with pytest.raises(HarnessError):
                await capture(session(page, tmp_path, entry))
        unpinned = session(page, tmp_path, "https://example.invalid/wiki/x/test")
        unpinned.entry_landing_url = ""
        with pytest.raises(HarnessError):
            await capture(unpinned)
        browser = session(page, tmp_path)
        browser.entry_landing_url = PAGE.replace("218", "999")
        with pytest.raises(HarnessError):
            await capture(browser)
        browser.entry_landing_url, browser.manual = PAGE, True
        with pytest.raises(HarnessError):
            await capture(browser)

    render(scenario)


def test_visual_read_discards_tiles_if_identity_or_control_changes(render, tmp_path, monkeypatch):
    async def scenario(page):
        original = page.screenshot
        for event in ("document", "url", "navigation", "article", "takeover"):
            await page.set_content("<article><p>Approved test article.</p></article>")
            browser = session(page, tmp_path)

            async def interrupt(**kwargs):
                png = await original(**kwargs)
                if event == "document":
                    await page.reload()
                elif event == "url":
                    await page.evaluate("history.replaceState(null, '', '?changed=true')")
                elif event == "navigation":
                    browser.navigation += 1
                elif event == "article":
                    await page.evaluate("document.querySelector('article').innerHTML='<p>Other page</p>'")
                else:
                    browser.pausing = True
                return png

            monkeypatch.setattr(page, "screenshot", interrupt)
            with pytest.raises(HarnessError) as error:
                await capture(browser)
            assert "Other page" not in str(error.value)
            assert await page.evaluate("document.adoptedStyleSheets.length") == 0
            await page.goto(PAGE)

    render(scenario)


def test_visual_read_reports_tile_and_byte_limits(render, tmp_path, monkeypatch):
    async def scenario(page):
        await page.set_content("<article style='height:8100px;width:120px'><p>Long article</p></article>")
        browser = session(page, tmp_path)
        result = await capture(browser)
        sizes = [len(base64.b64decode(tile, validate=True)) for tile in result["vision_tiles"]]
        assert len(sizes) == 6 and max(sizes) <= 2 * 1024 * 1024 and sum(sizes) <= 8 * 1024 * 1024
        assert any("six-image" in gap for gap in result["vision_gaps"])
        monkeypatch.setattr(vision, "_MAX_TOTAL", sizes[0])
        limited = await capture(browser)
        assert len(limited["vision_tiles"]) == 1 and any("byte" in gap for gap in limited["vision_gaps"])
        monkeypatch.setattr(vision, "_MAX_PNG", 1)
        oversized = await capture(browser)
        assert not oversized["vision_tiles"] and any("byte" in gap for gap in oversized["vision_gaps"])

    render(scenario)


def test_visual_read_splits_a_dense_canvas_without_rescaling(render, tmp_path):
    async def scenario(page):
        await page.set_content("""
            <article style='width:1200px'><canvas width=1200 height=840 style='display:block'></canvas></article>
            <script>
              const ctx = document.querySelector("canvas").getContext("2d");
              const image = ctx.createImageData(1200, 840);
              let seed = 42;
              for (let i=0; i<image.data.length; i+=4) {
                  seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5;
                  image.data[i] = seed & 255;
                  image.data[i+1] = (seed >>> 8) & 255;
                  image.data[i+2] = (seed >>> 16) & 255;
                  image.data[i+3] = 255;
              }
              ctx.putImageData(image, 0, 0);
            </script>
        """)
        result = await capture(session(page, tmp_path))
        assert not result["vision_gaps"]
        tiles = result["vision_tiles"]
        assert len(tiles) == 2
        assert all(len(base64.b64decode(tile, validate=True)) <= 2 * 1024 * 1024 for tile in tiles)
        samples = [await page.evaluate(_INSPECT, tile) for tile in tiles]
        assert all(sample["width"] == 1200 and sample["height"] == 420 for sample in samples)

    render(scenario)
