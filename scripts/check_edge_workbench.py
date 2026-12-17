"""Run a synthetic article-to-issue task through the local workbench and Windows Edge.

The simulated model must choose every form control from the preceding tool result.
Both work sites are intercepted in the disposable profile. Do not supply real URLs.
"""
import argparse
import asyncio
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import uuid

from playwright.async_api import async_playwright
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_harness.browser_controls import BROWSER_TOOL_NAMES
from agent_harness.config import ModelConfig
from agent_harness.server import create_app
from scripts.check_candidate import free_port
from scripts import check_confluence_edge as smoke
from scripts.check_edge_interactions import FIXTURE, JIRA

PROMPT = f"Quick read this Confluence article {smoke.URL} then create a Jira issue for a release check {JIRA}"
TITLE_PROMPT = f"Quick read this Confluence article {smoke.URL} then edit only its page title. Append one period and publish."
TITLE_PAGE = """<!doctype html><title>Review guide</title><main><h1>Review guide</h1>
<p id="body">Keep this paragraph unchanged. End marker.</p>
<button id="edit">Edit page</button><div id="form" hidden>
<label>Page title<input id="field"></label><button id="publish">Publish</button></div>
<div role="status" id="notice"></div></main>
<script>
const $ = id => document.getElementById(id), title = document.querySelector("h1");
title.textContent = localStorage.getItem("title") || title.textContent;
$("edit").onclick = () => {
    $("field").value = title.textContent;
    $("form").hidden = false;
};
$("publish").onclick = () => {
    title.textContent = $("field").value;
    localStorage.setItem("title", title.textContent);
    localStorage.setItem("count", String(Number(localStorage.getItem("count")) + 1));
    $("form").hidden = true;
    $("notice").textContent = "Page published successfully";
};
</script>"""


async def scenario(ctx, browsers, profile, launches, ocr, vision, *, title_only=False):
    if title_only:
        await ctx.route(smoke.URL, lambda route: route.fulfill(status=200, content_type="text/html", body=TITLE_PAGE))
    prompt = TITLE_PROMPT if title_only else PROMPT
    original = ""
    await ctx.route(JIRA, lambda route: route.fulfill(status=200, content_type="text/html", body=FIXTURE))
    data = Path(tempfile.mkdtemp(prefix="agent-lab-workbench-"))
    (data / "workspace").mkdir()
    steps = []

    class Model:
        def __init__(self, config):
            pass

        async def complete(self, messages, schemas, emit, tools=True):
            nonlocal original
            if prompt not in str(messages):
                return {"role":"assistant", "content":"OK"}
            index = len(steps)
            previous = json.loads(messages[-1]["content"])["result"] if index else {}
            if index == 0:
                name, args = "computer_open", {"url":smoke.URL}
            elif index == 1:
                name, args = "computer_observe", {}
            elif index == 2 and title_only:
                article = previous["confluence_page"]
                original = article["title"]
                assert original == "Review guide" and not original.endswith(".")
                assert article["next_cursor"] is None and "End marker" in article["text"]
                name, args = "computer_observe", {"panel":True}
            elif index == 2:
                article = previous["confluence_page"]
                assert article["cursor"] > 0 and article["next_cursor"] is None and "End marker" in article["text"]
                name, args = "computer_open", {"url":JIRA}
            elif index == 3 and not title_only:
                name, args = "computer_observe", {"panel":True}
            elif index < (6 if title_only else 7):
                action = ["begin","fill","submit"][index-(3 if title_only else 4)]
                control = next(i for i in previous["controls"] if action in i["actions"])
                if title_only:
                    assert control["label"] == {"begin":"Edit page", "fill":"Page title", "submit":"Publish"}[action]
                name = "computer_act"
                args = {"action":action, "observation":previous["id"], "element":control["id"]}
                if action == "fill":
                    args["value"] = original + "." if title_only else "Check release"
            elif title_only:
                assert "published" in previous["submission"]["confirmation"]
                return {"role":"assistant", "content":"Published the page title change."}
            else:
                assert previous["submission"]["issue_key"] == "DEMO-212"
                return {"role":"assistant", "content":"Created DEMO-212."}
            steps.append(name)
            return {"role":"assistant", "content":None, "tool_calls":[{
                "id":uuid.uuid4().hex, "type":"function",
                "function":{"name":BROWSER_TOOL_NAMES[name], "arguments":json.dumps(args)}}]}

    app = create_app(data, model_factory=Model)
    app.state.settings.models = {"fixture":ModelConfig(model="local-test", endpoint="https://gateway.invalid/inference")}
    app.state.settings.default_model = "fixture"
    app.state.manager.operational_browsers = browsers
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(.05)
        assert server.started
        async with async_playwright() as pw:
            edge = await pw.chromium.launch(channel="msedge", headless=True)
            try:
                page = await edge.new_page(viewport={"width":1440, "height":980})
                page.set_default_timeout(50000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"http://127.0.0.1:{port}")
                await page.locator("#previewWorkspace:visible, #browserSettings:visible").first.wait_for()
                if await page.locator("#previewWorkspace").is_visible():
                    await page.click("#previewWorkspace")
                await page.click("#browserSettings")
                await page.locator("#browserSave:enabled").wait_for()
                assert await page.input_value("[name=batch_size]") == "6"
                await page.select_option("[name=interaction]", "full")
                await page.fill("[name=overlap]", "23")
                await page.click("#browserSave")
                await page.wait_for_selector("#browserDialog", state="hidden")
                await page.click("#browserSettings")
                await page.locator("#browserSave:enabled").wait_for()
                assert await page.input_value("[name=overlap]") == "23"
                assert app.state.settings.execution.browser_use.interaction == "full"
                assert (app.state.settings.state_dir / "browser-preferences.yaml").exists()
                assert await page.locator("#browserDialog").evaluate("e => e.scrollWidth <= e.clientWidth")
                await page.click("#browserClose")
                await page.fill("#prompt", prompt)
                await page.click("#send")
                banner = page.locator("#approvalText")
                sites = [smoke.URL] if title_only else [smoke.URL, JIRA]
                for expected in [*sites, '"operation": "begin"', '"operation": "fill"', '"operation": "submit"']:
                    await banner.filter(has_text=expected).wait_for()
                    assert not await page.locator("#allowAll").is_visible()
                    if "submit" in expected or "fill" in expected:
                        assert (original + "." if title_only else "Check release") in await banner.inner_text()
                    print("Reviewed", expected)
                    await page.click("#approve")
                await page.locator("#runStatus").filter(has_text="Completed").wait_for()
                body = await page.locator("body").inner_text()
                assert "Verified in Edge" in body and not errors
                if title_only:
                    tab = ctx.pages[-1]
                    assert tab.url == smoke.URL and len(steps) == 6
                    await tab.reload()
                    readback = (await browsers.active.observe())["confluence_page"]
                    assert readback["title"] == original + "." and "Keep this paragraph unchanged." in readback["text"]
                    assert await tab.evaluate("localStorage.getItem('count')") == "1"
                    print("PASS - Full title read, reviewed single period, one publish, fresh read and intact body")
                    return
                assert "DEMO-212" in body
                assert len(steps) == 7 and await ctx.pages[-1].input_value("#summary") == "Check release"
                print("PASS - Local workbench, complete article, reviewed form and verified synthetic issue")
            finally:
                await edge.close()
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", action="store_true", help="Run the isolated Confluence page title check.")
    with patch.object(smoke, "verify", partial(scenario, title_only=parser.parse_args().title)):
        asyncio.run(smoke.main(False, False))
