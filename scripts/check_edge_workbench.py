"""Run a synthetic article-to-issue task through the local workbench and Windows Edge.

The simulated model must choose every form control from the preceding tool result.
Both work sites are intercepted in the disposable profile. Do not supply real URLs.
"""
import argparse
import asyncio
import base64
from functools import partial
import json
import struct
import zlib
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
TITLE_PROMPT = f"Quick read this Confluence article {smoke.URL} then add one period to the end of its title and publish. Preserve the body."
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


def toolbar_editor():
    toolbar = """<header role="toolbar" style="text-align:right">
    <a href="#" id="edit" aria-label="Pencil icon" title="Edit this page (E)">✎</a>
    <span onclick="localStorage.setItem('wrong','1')">
    <button>Share</button><button>Copy link</button><button aria-label="More actions">...</button>
    <button onclick="history.pushState({},'', '/wiki/pages/viewpreviousversions.action')">Version history</button>
    </span></header>"""
    return (TITLE_PAGE.replace('<button id="edit">Edit page</button>', '')
            .replace('<main>', toolbar+'<main>')
            .replace('onclick = () => {', 'onclick = (e) => {e.preventDefault();'))


def delayed_editor(custom):
    # A link, a body that becomes available first, unrelated fields and an unnamed input.
    label = "Revise document" if custom else "Edit this content"
    return (TITLE_PAGE.replace('<button id="edit">Edit page</button>',
                               f'<a href="#" id="edit">{label}</a>')
            .replace('<label>Page title<input id="field"></label>',
                     '<nav><ul><li>Skip to content</li></ul><input value="Review guide"></nav>'
                     '<textarea aria-label="Page content"></textarea>'
                     '<input aria-label="Add a comment" value="Review guide">'
                     '<input id="field" hidden style="width:60%">')
            .replace('onclick = () => {', 'onclick = (e) => {e.preventDefault();')
            .replace('$("form").hidden = false;', '$("form").hidden = false;'
                     'setTimeout(() => { $("field").hidden = false; }, 1800);'))


HUB = """<!doctype html><title>Team overview</title>
<header><button aria-label="Search Confluence (/)" onclick="this.nextElementSibling.hidden=false">Search</button>
<input type=search aria-label="Search Confluence" hidden></header>
<main><h1>Team overview</h1><p>Search for the release documents.</p><div id="results" hidden>
""" + "".join(f'<p><a href="/wiki/spaces/DEMO/pages/{300+n}/Notes">Notes {n}</a></p>' for n in range(45)) + """
<a href='""" + smoke.TARGET + """'>Release plan</a></div></main>
<script>
document.querySelector('input').oninput = e => {
    if (e.target.value === 'Release plan') {
        document.querySelector('#results').hidden = false;
    }
};
</script>"""
ARTICLE = """<!doctype html><title>Release plan</title>
<header><button aria-label="Page actions" aria-expanded="false"
 onclick="this.nextElementSibling.hidden=false;this.setAttribute('aria-expanded','true')">...</button>
<button role="menuitem" id="edit" aria-label="Edit this page (E)" hidden>Edit</button></header>
<div role="status" id="notice"></div>
<div id="form" hidden><label>Page title<input id="field"></label>
<button id="publish">Update page (Ctrl+Enter)</button></div>
<main><h1>Release plan</h1></main>
<section role="region" aria-label="Page content">
""" + "".join(f"<p>Step {n} of the release checklist requires review.</p>" for n in range(140)) + """
<p>Keep this paragraph unchanged. End marker.</p></section>
<textarea aria-label="Add a comment"></textarea>
<script>
const $ = id => document.getElementById(id), title = document.querySelector('h1'), start = location.pathname;
title.textContent = localStorage.getItem('title') || title.textContent;
$('edit').onclick = () => {
    $('field').value = title.textContent;
    $('form').hidden = false;
    history.pushState({}, '', '/wiki/spaces/DEMO/pages/edit-v2/221');
};
$('publish').onclick = () => {
    title.textContent = $('field').value;
    localStorage.setItem('title', title.textContent);
    localStorage.setItem('count', String(Number(localStorage.getItem('count')) + 1));
    $('form').hidden = true;
    history.pushState({}, '', start);
    $('notice').textContent = 'Page updated successfully';
};
</script>"""


ICONS = """<!doctype html><title>Review guide</title>
<style>button{height:46px;width:72px;border:0}#edit{background:#24a381}#publish{background:#db7627}
input{background:#ff00ff}#notice{background:#134aa1;color:white}</style>
<header><button onclick="localStorage.setItem('wrong','1')">☆</button>
<button id="edit"><svg width="30" height="22"><path stroke="white" stroke-width="5" d="M4 19 L25 3"/></svg></button>
<button disabled>Delete</button></header>
<main><h1>Review guide</h1><p>Keep this paragraph unchanged. End marker.</p></main>
<div id="form" hidden><label>Page title<input id="field"></label>
<button id="publish"><svg width="30" height="22"><path stroke="white" fill="none" stroke-width="4" d="M2 9 L12 20 L27 2"/></svg></button></div>
<div role="status" id="notice"></div><input aria-label="Notes" value="Synthetic hidden field">
<script>
const $ = id => document.getElementById(id), title = document.querySelector("h1");
title.textContent = localStorage.getItem("title") || title.textContent;
$("edit").onclick = () => {
    $("field").value = title.textContent;
    $("edit").hidden = true;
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


def icon_link():
    # No eligible numbered buttons before the editor opens. Pixel discovery has
    # to identify the unlabelled same-document link beside a real decoy.
    return (ICONS.replace('<header><button onclick', '<header role="toolbar"><button aria-label="More actions" onclick')
            .replace('<button id="edit">','<a href="#" id="edit" style="display:inline-block;width:72px;height:46px">')
            .replace('</svg></button>', '</svg></a>', 1)
            .replace('$("edit").onclick = () => {','$("edit").onclick = e => { e.preventDefault();')
            .replace('$("edit").hidden = true;', '$("edit").style.display = "none";'))


def inspect_icons(parts, stages):
    """Local image oracle reads real PNG pixels. Never look up the icon by DOM, label or fixed position."""
    def image(part):
        raw = base64.b64decode(part["image_url"]["url"].split(",")[1], validate=True)
        w, h = struct.unpack(">II", raw[16:24])
        pixels = zlib.decompress(raw[41:-16])
        assert len(pixels) == h*(3*w+1) and b"\xff\x00\xff"*6 not in pixels
        return pixels, 3*w+1
    text = parts[0]["text"]
    pixels, stride = image(parts[1])
    edit, publish, success = (bytes.fromhex(value) for value in ("24a381","db7627","134aa1"))
    if len(parts) == 2:
        target, colour = ("edit",edit) if '"edit"' in text else ("publish",publish)
        if target == "edit" and "incomplete" in text:
            assert "from the top left {}" in text
            spans = []
            for y in range(len(pixels)//stride):
                line = pixels[y*stride+1:(y+1)*stride]
                if colour*6 in line:
                    spans.append((y,line.index(colour*6)//3,line.rindex(colour*6)//3+6))
            region = [min(l for _,l,_ in spans), spans[0][0], max(r for _,_,r in spans),spans[-1][0]+1]
            stages.append(target)
            return {"target":target, "box":region, "confident":True}
        boxes = json.JSONDecoder().raw_decode(text[text.index('{"1"'):])[0]
        matches = []
        for n, (x,y,right,bottom) in boxes.items():
            if any(colour*6 in pixels[row*stride+1+x*3:row*stride+1+right*3] for row in range(y,bottom)):
                matches.append(int(n))
        assert len(matches) == 1
        stages.append(target)
        return {"target":target, "id":matches[0], "confident":True}
    after, _ = image(parts[2])
    assert ((edit*6 in pixels and publish*6 in after and edit*6 not in after) or
            (publish*6 in pixels and success*6 in after and publish*6 not in after))
    stages.append("verified")
    return {"verified":True}


async def stale_buttons(ctx, browsers, profile, *_):
    """Keep these negative checks in the intercepted disposable context. Never issue a second click."""
    from agent_harness.errors import HarnessError
    await ctx.route(smoke.URL, lambda route: route.fulfill(content_type="text/html", body=ICONS))
    await browsers.open("stale-controls", profile, smoke.URL, for_agent=True)
    b, page = browsers.active, ctx.pages[-1]
    async def proposal():
        view = await b.work_control(dict(action="inspect"))
        scope = dict(revision=view["panel_revision"],binding=view["visual_binding"])
        frame = await b.work_control(dict(action="visual_capture", **scope))
        boxes = {n:c["rect"] for n,c in enumerate(frame["candidates"],1)}
        parts = [{"text":'Target "edit" '+json.dumps(boxes)},
                 {"image_url":{"url":"data:image/png;base64,"+frame["image"]}}]
        selected = inspect_icons(parts, [])
        icon = frame["candidates"][selected["id"]-1]
        proof = {k:frame[k] for k in ("tab","document","pixels")}
        return dict(action="begin",key=icon["key"],visual={**proof,"rect":icon["rect"]}, **scope)
    async def refuse(request):
        try:
            await b.work_control(request)
        except HarnessError as exc:
            assert exc.code == "computer_use_blocked"
        else:
            raise AssertionError("A stale visual selection was accepted.")
        assert all([not await p.is_visible("#form") and not await p.evaluate("localStorage.getItem('wrong')")
                    for p in ctx.pages[1:]])
    await asyncio.sleep(.5)
    first = await proposal()
    await page.evaluate("document.querySelector('#edit').style.backgroundColor = 'red'")
    await asyncio.sleep(.35)
    await refuse(first)
    print("PASS - Changed pixels at the same button position prevented input")
    await page.evaluate("document.querySelector('#edit').style.backgroundColor = ''")
    await asyncio.sleep(.35)
    second = await proposal()
    await smoke.open_fixture_tab(ctx, smoke.URL)
    await asyncio.sleep(.5)
    await refuse(second)
    print("PASS - A second tab at the same URL could not reuse a visual selection")


async def scenario(ctx, browsers, profile, launches, ocr, vision, *, title_only=False, read_only=False, journey=False, visual=False, delayed=False, document=False, native_tab=None, replan=False, compare=False):
    target_url = smoke.DOCUMENT if document else smoke.URL
    if document:
        browsers.work_edge_documents = {target_url}
    title_only = title_only or visual or delayed or document
    stages = []
    if journey:
        await ctx.route(smoke.URL, lambda route: route.fulfill(content_type="text/html", body=HUB))
        await ctx.route(smoke.TARGET, lambda route: route.fulfill(content_type="text/html", body=ARTICLE))
    elif title_only or read_only:
        html = delayed_editor(document) if delayed or document else icon_link() if visual else toolbar_editor()
        await ctx.route(target_url, lambda route: route.fulfill(status=200, content_type="text/html", body=html))
    prompt = TITLE_PROMPT if title_only else PROMPT
    if document:
        prompt = TITLE_PROMPT.replace(smoke.URL, target_url).replace("Confluence article", "document")
    if visual or compare:
        prompt = TITLE_PROMPT.replace("Quick read", "Read")
    if journey:
        prompt = (f'From this Confluence team overview {smoke.URL} find the article "Release plan", '
                  'quick read the entire article, then edit only its page title by appending one period and publish. Use text only.')
    if read_only:
        prompt = f"Quick read this Confluence article {smoke.URL} and summarize it. Use text only."
    if read_only or native_tab:
        prior = ctx.pages[0]
        await prior.evaluate("window.keep = 'unsaved'")
    original = ""
    await ctx.route(JIRA, lambda route: route.fulfill(status=200, content_type="text/html", body=FIXTURE))
    data = Path(tempfile.mkdtemp(prefix="agent-lab-workbench-"))
    (data / "workspace").mkdir()
    steps = []
    rejected_panel = None
    compared_id = None

    class Model:
        def __init__(self, config):
            pass

        async def complete(self, messages, schemas, emit, tools=True):
            nonlocal original, rejected_panel, compared_id
            if compare and isinstance(messages[-1]["content"],list):
                parts = messages[-1]["content"]
                assert not tools and not schemas and compared_id is not None
                assert "Find the current document editor" in parts[0]["text"]
                assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")
                return {"role":"assistant","content":json.dumps({"ranked_ids":[compared_id]})}
            if visual and isinstance(messages[-1]["content"],list):
                assert not tools and not schemas
                return {"role":"assistant","content":json.dumps(inspect_icons(messages[-1]["content"], stages))}
            if prompt not in str(messages):
                return {"role":"assistant", "content":"OK"}
            index = len(steps)
            last = json.loads(messages[-1]["content"]) if index else {}
            if replan and index == 3:
                if rejected_panel is None:
                    rejected_panel = last
                    view = last["result"]
                    item = next(i for i in view["controls"] if "history" in i["actions"])
                    args = dict(action="history", observation=view["id"], element=item["id"],
                                action_reason="Compare earlier revisions")
                    return {"role":"assistant","content":None,"tool_calls":[{
                        "id":uuid.uuid4().hex,"type":"function","function":{
                            "name":BROWSER_TOOL_NAMES["computer_act"], "arguments":json.dumps(args)}}]}
                assert last["error"]["code"] == "operation_rejected"
                assert last["error"]["guidance"] == "Use the current revision."
                last = rejected_panel
            if last.get("error"):
                print("Fixture tool error", index, last["error"].get("message"))
            previous = last["result"] if index else {}
            if compare and index == 3:
                if compared_id is None:
                    controls = previous["controls"]
                    compared_id = next(i["id"] for i in controls if "begin" in i["actions"])
                    row = next(i for i in controls if "visual_compare" in i["actions"])
                    assert compared_id in row["candidates"] and len(row["candidates"]) > 1
                    args = dict(action="visual_compare",observation=previous["id"],element=row["id"],
                                value="Find the current document editor")
                    return {"role":"assistant","content":None,"tool_calls":[{
                        "id":uuid.uuid4().hex,"type":"function","function":{
                            "name":BROWSER_TOOL_NAMES["computer_act"],"arguments":json.dumps(args)}}]}
                rank = previous["visual_comparison"]
                assert rank["ranked_ids"] == [compared_id] and rank["current"] and not rank["input_sent"]
                print("PASS - Reviewed comparison ranked existing controls without input")
            if index == 0:
                name, args = "computer_open", {"url":target_url}
            elif journey:
                if index in (2, 3):
                    action = "open_search" if index == 2 else "quick_search"
                    control = next(i for i in previous["controls"] if action in i["actions"])
                    name = "computer_act"
                    args = dict(action=action, observation=previous["id"], element=control["id"])
                    if index == 3:
                        args["value"] = "Release plan"
                elif index in (1, 5, 6):
                    if index == 6:
                        article = previous["confluence_page"]
                        original = article["title"]
                        assert original == "Release plan" and article["cursor"] > 0
                        assert article["next_cursor"] is None and "End marker" in article["text"]
                    name, args = "computer_observe", {"panel":True} if index != 5 else {}
                elif index == 4:
                    hit = next(i for i in previous["links"] if i["title"] == "Release plan")
                    assert previous["truncated"] and hit["url"] == smoke.TARGET
                    name, args = "computer_open", {"url":hit["url"]}
                elif index == 11:
                    assert previous["submission"]["title_verified"] and previous["submission"]["body_revision_verified"]
                    return {"role":"assistant", "content":"Verified the published title and unchanged body."}
                else:
                    action = {7:"menu", 8:"begin", 9:"fill", 10:"submit"}[index]
                    control = next(i for i in previous["controls"] if action in i["actions"])
                    assert control["label"] != "Add a comment"
                    name = "computer_act"
                    args = dict(action=action, observation=previous["id"], element=control["id"])
                    if action == "fill":
                        args["value"] = original + "."
            elif index == 1:
                if delayed or document:
                    assert previous["interaction"] == "full" and not previous["read_only"]
                name, args = "computer_observe", {}
            elif index == 2 and (title_only or read_only):
                article = previous["confluence_page"]
                original = article["title"]
                assert original == "Review guide" and not original.endswith(".")
                assert article["next_cursor"] is None and "End marker" in article["text"]
                if read_only:
                    return {"role":"assistant", "content":"Review guide ends with End marker."}
                name, args = "computer_observe", {"panel":True}
            elif index == 2:
                article = previous["confluence_page"]
                assert article["cursor"] > 0 and article["next_cursor"] is None and "End marker" in article["text"]
                name, args = "computer_open", {"url":JIRA}
            elif index == 3 and not title_only:
                name, args = "computer_observe", {"panel":True}
            elif visual and index in (3,4,6,7):
                action = "visual_locate" if index in (3,6) else "visual_click"
                if index == 4:
                    assert previous["visual_proposal"]["source"] == "region matched to Edge"
                control = next(i for i in previous["controls"] if action in i["actions"])
                name = "computer_act"
                args = dict(action=action,observation=previous["id"],element=control["id"])
            elif index < (6 if title_only else 7):
                if visual:
                    assert previous["visual_verification"]["verified"]
                action = "fill" if visual else ["begin","fill","submit"][index-(3 if title_only else 4)]
                control = next(i for i in previous["controls"] if action in i["actions"])
                if title_only:
                    if action == "begin":
                        assert control["actions"] == ["begin"]
                        if not (delayed or document):
                            labels = {i["label"] for i in previous["page_map"]}
                            assert {"Pencil icon","Share","Copy link","More actions","Version history"} <= labels, labels
                            assert any("menu" in i["actions"] for i in previous["controls"])
                            assert any("history" in i["actions"] for i in previous["controls"])
                            assert previous["authorization"]["history"] == "review"
                    if delayed or document:
                        assert not any(i["label"] in {"Add a comment", "Skip to content"} for i in previous["controls"])
                        if action == "fill":
                            assert "current value" in control["evidence"]
                    assert control["label"] == {"begin":("Revise document" if document else "Edit this content" if delayed else "Edit page"), "fill":"Page title", "submit":"Publish"}[action]
                name = "computer_act"
                args = {"action":action, "observation":previous["id"], "element":control["id"]}
                if action == "fill":
                    args["value"] = original + "." if title_only else "Check release"
            elif title_only:
                if visual:
                    assert previous["visual_verification"]["verified"]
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
    if document:
        app.state.settings.execution.work_edge_documents = [target_url]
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
            edge = None if native_tab else await pw.chromium.launch(channel="msedge", headless=True)
            try:
                if native_tab:
                    # Only the fixture's loopback workbench may reach a server. All test sites stay offline.
                    async def local(route):
                        await route.fulfill(response=await route.fetch(max_redirects=0))
                    await ctx.route(f"http://127.0.0.1:{port}/**", local)
                    page = ctx.pages[0] if native_tab == "single" else await ctx.new_page()
                    await page.bring_to_front()
                    opened = []
                    ctx.on("page", lambda new: opened.append(new))
                else:
                    # The separate headless harness cannot receive a visible work tab.
                    page = await edge.new_page(viewport={"width":1440, "height":980},
                                               user_agent="OfflineWorkbenchFixture/1.0")
                    await page.context.route("**/*", lambda route: route.continue_()
                        if route.request.url.startswith(f"http://127.0.0.1:{port}/") else route.abort())
                page.set_default_timeout(50000)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                await page.goto(f"http://127.0.0.1:{port}")
                original_tabs = list(ctx.pages)
                await page.locator("#previewWorkspace:visible, #browserSettings:visible").first.wait_for()
                if await page.locator("#previewWorkspace").is_visible():
                    await page.click("#previewWorkspace")
                await page.click("#browserSettings")
                await page.locator("#browserSave:enabled").wait_for()
                assert await page.input_value("[name=batch_size]") == "6"
                await page.select_option("[name=interaction]", "full")
                if visual or compare:
                    assert await page.is_checked("[name=visual_controls]")
                    await page.select_option("[name=reading]", "quick")
                    assert await page.is_disabled("[name=visual_controls]")
                    await page.select_option("[name=reading]", "adaptive")
                    assert await page.is_enabled("[name=visual_controls]")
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
                sites = [target_url] if title_only or read_only else [smoke.URL, JIRA]
                actions = [] if read_only else ['"operation": "begin"', '"operation": "fill"', '"operation": "submit"']
                if visual:
                    pair = ['"operation": "visual_locate"', '"operation": "visual_click"']
                    actions = [*pair, '"operation": "fill"', *pair]
                if journey:
                    sites = [smoke.URL, '"operation": "open_search"', '"operation": "quick_search"', smoke.TARGET, '"operation": "menu"']
                if compare:
                    actions.insert(0, '"operation": "visual_compare"')
                if replan:
                    actions.insert(0, '"operation": "history"')
                for expected in [*sites, *actions]:
                    await banner.filter(has_text=expected).wait_for()
                    if native_tab:
                        await page.wait_for_function("document.title.includes('Approval needed') && !document.hidden", timeout=8000)
                    assert not await page.locator("#allowAll").is_visible()
                    if "visual" in expected:
                        assert "gateway.invalid" in await banner.inner_text()
                    if "visual_compare" in expected:
                        assert "Find the current document editor" in await banner.inner_text()
                    if "visual_click" in expected:
                        assert "button_box" in await banner.inner_text()
                    if "submit" in expected or "fill" in expected:
                        assert (original + "." if title_only or journey else "Check release") in await banner.inner_text()
                    if "history" in expected:
                        assert "Compare earlier revisions" in await banner.inner_text()
                        await page.fill("#reviewGuidance", "Use the current revision.")
                        await page.click("#replan")
                        print("Rejected navigation with guidance")
                        continue
                    print("Reviewed", expected)
                    await page.click("#approve")
                await page.locator("#runStatus").filter(has_text="Completed").wait_for()
                body = await page.locator("body").inner_text()
                if read_only:
                    assert "End marker" in body and not errors and len(steps) == 2
                    for _ in range(30):
                        if ctx.pages == original_tabs:
                            break
                        await asyncio.sleep(.1)
                    if native_tab:
                        assert not launches and len(opened) == 1 and opened[0].is_closed()
                    else:
                        assert launches == [smoke.URL]
                    assert ctx.pages == original_tabs and browsers.active is None
                    if prior != page:
                        assert await prior.evaluate("window.keep") == "unsaved"
                    print("PASS - Workbench completed a read and closed only its own new tab")
                    return
                assert "Verified in Edge" in body and not errors
                if journey:
                    tab = ctx.pages[-1]
                    assert tab.url == smoke.TARGET and len(steps) == 11 and launches == [smoke.URL, smoke.TARGET]
                    assert await tab.input_value("textarea") == ""
                    await tab.reload()
                    assert await tab.inner_text("h1") == original + "."
                    assert "End marker" in await tab.inner_text("section")
                    assert await tab.evaluate("localStorage.getItem('count')") == "1"
                    print("PASS - Team overview, site search, result 46, complete article, menu, edit, update and reload")
                    return
                if title_only:
                    tab = ctx.pages[-1]
                    # Each visual proposal now returns to the main model for an explicit decision.
                    assert tab.url == target_url and len(steps) == (8 if visual else 6)
                    if visual:
                        assert steps[3:] == ["computer_act"] * 5
                    assert not await tab.evaluate("localStorage.getItem('wrong')")
                    if native_tab:
                        assert not launches and opened == [tab] and ctx.pages == [*original_tabs, tab]
                        if prior != page:
                            assert await prior.evaluate("window.keep") == "unsaved"
                    if delayed or document:
                        assert await tab.input_value("nav input") == "Review guide"
                        assert await tab.input_value("[aria-label='Add a comment']") == "Review guide"
                    await tab.reload()
                    readback = (await browsers.active.observe())["confluence_page"]
                    assert readback["title"] == original + "." and "Keep this paragraph unchanged." in readback["text"]
                    assert await tab.evaluate("localStorage.getItem('count')") == "1"
                    if compare:
                        assert all(b"iVBORw0KGgo" not in path.read_bytes() for path in data.rglob("runs.sqlite3*"))
                    if visual:
                        assert stages == ["edit","verified","publish","verified"]
                        assert not await tab.evaluate("localStorage.getItem('wrong')")
                        assert all(b"iVBORw0KGgo" not in path.read_bytes() for path in data.rglob("runs.sqlite3*"))
                        print("PASS - Masked pixels, icon edit and publish, two verified clicks, no decoy or stored PNG")
                    else:
                        print("PASS - Full title read, reviewed single period, one publish, fresh read and intact body")
                    return
                assert "DEMO-212" in body
                assert len(steps) == 7 and await ctx.pages[-1].input_value("#summary") == "Check release"
                print("PASS - Local workbench, complete article, reviewed form and verified synthetic issue")
            finally:
                if edge:
                    await edge.close()
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    parser.add_argument("--compare", action="store_true", help="Review a masked comparison before choosing an action.")
    parser.add_argument("--replan", action="store_true", help="Reject an optional navigation before the title edit.")
    modes.add_argument("--title", action="store_true", help="Run the isolated Confluence page title check.")
    modes.add_argument("--read", action="store_true", help="Check cleanup after a verified single article read.")
    parser.add_argument("--native-tab", choices=("single", "multiple", "windows"),
                        help="Use a visible workbench in the isolated Edge window and its actual approval click.")
    modes.add_argument("--journey", action="store_true", help="Search from a team page and edit the discovered article.")
    modes.add_argument("--visual", action="store_true", help="Find a same-page icon link without numbered candidates and verify an icon button.")
    modes.add_argument("--delayed", action="store_true", help="Delayed unnamed title, link and sidebar decoys.")
    modes.add_argument("--document", action="store_true", help="Opt-in exact document on a different site layout.")
    modes.add_argument("--visual-stale", action="store_true", help="Reject a changed icon and an identical-looking new tab.")
    args = parser.parse_args()
    if args.compare and (not args.title or args.replan):
        parser.error("Use --title with --compare in a separate run from --replan")
    if args.replan and not args.title:
        parser.error("Use --title with --replan")
    if args.native_tab == "windows" and not args.read:
        parser.error("Use --read to check two isolated windows")
    if args.native_tab and not (args.read or args.title or args.document or args.delayed or args.visual):
        parser.error("--native-tab requires --read, --title, --document, --visual or --delayed")
    check = stale_buttons if args.visual_stale else partial(
        scenario, title_only=args.title, read_only=args.read, journey=args.journey, visual=args.visual,
        delayed=args.delayed, document=args.document, native_tab=args.native_tab, replan=args.replan, compare=args.compare)
    with patch.object(smoke, "verify", check):
        asyncio.run(smoke.main(False, False, extra_window=args.native_tab == "windows"))
