"""Exercise the production read path against synthetic documents in a disposable Edge profile."""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.async_api import async_playwright
from agent_harness import work_edge
from agent_harness.work_edge import elevated
from agent_harness.config import ModelConfig
from agent_harness.errors import HarnessError
from agent_harness.operational_browser import OperationalBrowsers
from agent_harness.runtime.confluence_vision import ArticleVision
from agent_harness.runtime.model import ModelClient

URL = "https://example.invalid/wiki/spaces/DEMO/pages/218/Release+Guide"
OTHER = URL.replace("218", "219")
LOGIN = URL.replace("218", "220")
DOCUMENT = "https://example.invalid/handbook/weekly-brief"
TARGET = "https://example.invalid/wiki/spaces/DEMO/pages/221/Release+plan"
JIRA = "https://example.invalid/jira/"
ARTICLE = """<!doctype html><meta charset=utf-8><title>Release Guide - Demo</title>
<nav><h2>Recent</h2><span>Unrelated navigation</span></nav>
<main><h1>Release Guide</h1><h2>Introduction</h2>
<p>The first step is Tuesday.</p><p>OUTSIDE IMAGE</p>
<img width=400 height=72 alt="Embedded graph" id="probe" style="display:block;margin-top:1600px">
<script>const canvas=document.createElement('canvas');canvas.width=400;canvas.height=72;
const ctx=canvas.getContext('2d');ctx.fillStyle='white';ctx.fillRect(0,0,400,72);
ctx.fillStyle='black';ctx.font='bold 40px Arial';ctx.fillText('TARGET TEXT',20,50);document.querySelector('#probe').src=canvas.toDataURL();</script>
<h2>Plan</h2><table><tr><th>Name</th><th>Quantity</th></tr><tr><td>East</td><td>42</td></tr></table>
<ul><li>Read <a href="/wiki/spaces/DEMO/pages/231/Related?token=private">related guide</a>.</li></ul>
<p hidden>Private draft</p><input value="Private input"><details><summary>Show details</summary>Private notes</details>
<aside>Other navigation</aside>
""" + "".join("<p>Line %d. Lorem ipsum.</p>" % n for n in range(440)) + """
<h2>Closing</h2><p>End marker. Contact the duty lead.</p></main><footer>Other notes</footer>"""


def require_normal_session(windows):
    for pid in {os.getpid(), *(pid for _, pid in windows)}:
        status = elevated(pid)
        if status is not False:
            reason = "is elevated" if status else "has unknown privileges"
            who = "The test process" if pid == os.getpid() else "An Edge window"
            raise SystemExit(f"BLOCKED - {who} {reason}. Skip the offline Edge check. "
                             "Use a normal Windows session. Do not restart Edge or retry automatically.")


async def fixture(route):
    address = route.request.url
    html = ARTICLE if address == URL else "<title>Other page</title><main><p>Private page</p></main>"
    if address == LOGIN:
        html = "<title>Sign in</title><input type=password value=Private>"
    if address not in {URL, OTHER, LOGIN}:
        return await route.abort()
    await route.fulfill(status=200, content_type="text/html", body=html)


async def open_fixture_tab(ctx, url):
    if url not in {URL, LOGIN, JIRA, TARGET, DOCUMENT} or not url.startswith("https://example.invalid/"):
        raise RuntimeError("BLOCKED - Unexpected offline page. No external link was opened.")
    page = await ctx.new_page()
    response = await page.goto(url, wait_until="domcontentloaded")
    if not response or response.status != 200 or page.url != url:
        raise RuntimeError("BLOCKED - The isolated Edge tab did not load the requested fixture.")
    await page.bring_to_front()


async def verify_vision(page, browsers):
    await page.set_content("""<!doctype html><title>Release guide</title>
        <nav style="background:#00ff00;height:60px">Outside the article</nav>
        <main><h1>Release guide</h1><p>Follow the two stages.</p>
        <canvas id="flow" width="480" height="100" role="img" aria-label="Process"></canvas>
        <script>(() => {
        const ctx = document.querySelector('#flow').getContext('2d');
        ctx.fillStyle='#cc6633';ctx.fillRect(30,10,130,70);
        ctx.fillStyle='#3366cc';ctx.fillRect(250,10,130,70);
        ctx.font='bold 22px Arial';ctx.fillStyle='white';
        ctx.fillText('Review',50,55);ctx.fillText('Release',270,55);
        ctx.fillStyle='black';ctx.fillText('────▶',164,50);
        })()</script><p>End of process.</p></main>""")
    assert await page.evaluate("document.querySelector('#flow').getContext('2d').getImageData(36,18,1,1).data[0] === 204")
    await page.bring_to_front()
    browser = browsers.active
    result = await browser.observe()
    assert "Follow the two stages" in result["confluence_page"]["text"]
    approvals, events, received = [], [], []

    async def approve(call_id, name, args):
        approvals.append(args)
        return args["url"] == URL and args["operation"] == "confluence_vision"

    async def emit(kind, data):
        events.append((kind, data))

    async def offline_model(request):
        body = json.loads(request.content)
        assert "tools" not in body and len(body["messages"]) == 2
        image = body["messages"][1]["content"][1]["image_url"]["url"]
        assert image.startswith("data:image/png;base64,")
        # Decode the actual outgoing PNG inside the isolated synthetic page. No model service is contacted.
        colors = await page.evaluate("""async encoded => {
            const bytes = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
            const bitmap = await createImageBitmap(new Blob([bytes], {type: 'image/png'}));
            const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
            const ctx = canvas.getContext('2d');
            ctx.drawImage(bitmap, 0, 0);
            const pixels = ctx.getImageData(0, 0, bitmap.width, bitmap.height).data;
            const counts = [0, 0, 0];
            for(let i = 0; i < pixels.length; i += 4) {
                const rgb = (pixels[i] << 16) + (pixels[i+1] << 8) + pixels[i+2];
                if(rgb === 0xcc6633) counts[0]++;
                if(rgb === 0x3366cc) counts[1]++;
                if(rgb === 0x00ff00) counts[2]++;
            }
            return counts;
        }""", image.split(",", 1)[1])
        received.append(colors)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Synthetic process diagram."}}]})

    await ArticleVision().read(result, expected_url=URL, browser=browser, current=lambda: browsers.active,
        config=ModelConfig(endpoint="https://model.invalid", model="offline-check", context_window=8192),
        factory=lambda cfg: ModelClient(cfg, httpx.MockTransport(offline_model)), approve=approve, call_id="check",
        check_current=lambda: None, claim_step=None, remaining=6, emit=emit)
    evidence = result["visual_evidence"]
    assert len(approvals) == 1 and received and evidence["tiles_read"] == len(received), evidence
    assert any(min(colors[:2]) > 500 for colors in received) and not any(c[2] for c in received), received
    assert "image/png" not in str((events, result)) and "iVBORw0KGgo" not in str((events, result))
    print("PASS - Real article PNG reached a simulated model with both diagram colors and no navigation marker")


async def verify(ctx, browsers, data, launches, check_ocr, check_vision):
    status = await browsers.open("smoke", data, URL, for_agent=True)
    assert status["state"] == "agent", status
    assert len(ctx.pages) == 2 and ctx.pages[0].url == OTHER and len(launches) == 1
    print("PASS - New tab in the same Edge window with the previous tab intact")
    browser = browsers.active
    article = (await browser.observe())["confluence_page"]
    assert "East | 42" in article["text"] and "Name | Quantity" in article["text"]
    assert len(article["links"]) == 1 and "private" not in str(article).lower()
    assert article["partial"] and any("Collapsed" in gap for gap in article["gaps"])
    assert "navigation" not in article["text"] and "TARGET TEXT" not in article["text"]
    text, blocks = article["text"], 1
    while article["next_cursor"] is not None:
        article = (await browser.observe(cursor=article["next_cursor"]))["confluence_page"]
        blocks += 1
        text += article["text"]
    assert "End marker" in text and "Line 439." in text and "Private" not in text
    print(f"PASS - {len(text)} characters in {blocks} chunks, table, link and gaps")
    assert "End marker" in (await browser.observe("Closing"))["section"]["passage"]
    print("PASS - Targeted heading after long body")
    await browsers.close()
    assert len(ctx.pages) == 2
    browsers.work_edge_image_ocr = check_ocr
    status = await browsers.open("smoke", data, URL, for_agent=True)
    assert status["attachment"] == "existing_tab" and len(launches) == 1
    print("PASS - Reused the selected tab without an extra launch")
    if check_ocr:
        article = (await browsers.active.observe())["confluence_page"]
        lines = [line for line in article["text"].splitlines() if "[Image OCR]" in line]
        assert lines and "TARGET TEXT" in lines[0].upper() and "OUTSIDE" not in lines[0], article["gaps"]
        assert await ctx.pages[1].evaluate("scrollY") > 0
        print("PASS - Scrolled to the image and recognized only the target label")
    if check_vision:
        await verify_vision(ctx.pages[1], browsers)
    await ctx.pages[0].bring_to_front()
    await asyncio.sleep(.4)
    try:
        await browsers.active.observe()
    except HarnessError as exc:
        assert exc.code == "computer_use_blocked" and browsers.active.manual
    else:
        raise AssertionError("Changed tab accepted")
    print("PASS - Refused the unrelated selected tab")
    await browsers.close()
    status = await browsers.open("smoke", data, LOGIN, for_agent=True)
    assert status["state"] == "manual" and len(ctx.pages) == 3
    await ctx.pages[-1].set_content("<title>Article</title><main><h1>Demo</h1><p>Welcome back.</p></main>")
    assert (await browsers.active.resume())["state"] == "agent"
    assert "Welcome back." in (await browsers.active.observe())["confluence_page"]["text"]
    print("PASS - Paused on sign-in and continued on manual return")


async def main(check_ocr, check_vision, *, extra_window=False):
    # Playwright supplies the offline fixture only. The production reader uses Windows accessibility.
    if sys.platform != "win32":
        raise SystemExit("BLOCKED - The offline Edge check requires an interactive Windows desktop.")
    exe, windows = work_edge.find_edge(), work_edge.edge_windows
    before = windows(exe)
    require_normal_session(before)
    data = Path(tempfile.mkdtemp(prefix="agent-lab-test-profile-"))
    async with async_playwright() as engine:
        ctx = await engine.chromium.launch_persistent_context(str(data), channel="msedge", headless=False,
                                                             no_viewport=True, offline=True, service_workers="block")
        browsers = OperationalBrowsers()
        try:
            cdp = await ctx.browser.new_browser_cdp_session()
            info = await cdp.send("SystemInfo.getProcessInfo")
            pid = next(row["id"] for row in info["processInfo"] if row["type"] == "browser")
            isolated = {pair for pair in windows(exe) - before if pair[1] == pid}
            if len(isolated) != 1 or any(old_pid == pid for _, old_pid in before) or len(ctx.pages) != 1:
                raise SystemExit("BLOCKED - Cannot identify a single disposable Edge window. Skip this check.")
            require_normal_session(isolated)
            await ctx.route("**/*", fixture)
            await ctx.pages[0].goto(OTHER)
            await asyncio.sleep(.4)
            if extra_window:
                original = ctx.pages[0]
                async with ctx.expect_page() as created:
                    await original.evaluate("() => void window.open('about:blank', 'extraWindow', 'popup,width=650,height=500')")
                other = await created.value
                await other.evaluate("window.unsaved='keep draft'")
                await asyncio.sleep(.6)
                both = {pair for pair in windows(exe) if pair[1] == pid}
                if len(both) != 2 or not isolated < both:
                    raise SystemExit("BLOCKED - Cannot verify two disposable Edge windows.")
                require_normal_session(both)
                isolated = both
                await original.bring_to_front()
            launches = []

            async def launch(browser):
                if not browser.use_tab or browser.profile or not windows(exe) & isolated:
                    raise RuntimeError("BLOCKED - Offline checks require their own Edge window.")
                await open_fixture_tab(ctx, browser.entry_url)
                launches.append(browser.entry_url)

            with (patch.object(work_edge, "edge_windows", lambda path: windows(path) & isolated),
                  patch.object(work_edge.WorkEdgeBrowser, "_launch_link", launch),
                  patch.object(work_edge, "edge_window_args", side_effect=AssertionError("External Edge launch"))):
                await verify(ctx, browsers, data, launches, check_ocr, check_vision)
                if extra_window:
                    assert isolated <= windows(exe) and await other.evaluate("window.unsaved") == "keep draft"
                    print("PASS - Both original windows, both drafts and the workbench are intact")
        finally:
            await browsers.close()
            await ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ocr", action="store_true", help="Also verify Windows OCR on a synthetic image.")
    parser.add_argument("--vision", action="store_true", help="Verify cropped article images with an offline model.")
    options = parser.parse_args()
    asyncio.run(main(options.ocr, options.vision))
