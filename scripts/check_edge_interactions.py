"""Offline Edge acceptance checks. Use only the synthetic tab and the disposable profile from check_confluence_edge."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import check_confluence_edge as smoke
from agent_harness.config import BrowserPreferences
from agent_harness.runtime.edge_task import EdgeTask

JIRA = smoke.JIRA
FIXTURE = """<meta charset=utf-8><title>Review</title>
<nav><input type=search aria-label="Search" onkeydown="if(event.key=='Enter')document.getElementById('out').innerText='Search '+this.value"><button id='create' onclick='document.getElementById("form").hidden=false'>Create</button></nav>
<main><h1>Review</h1><p>Hello there.</p><details><summary>Decision matrix</summary><p>Hidden facts here</p></details>
<button role=tab onclick='document.getElementById("out").innerText="Tab changed"'>History</button>
<div id='form' hidden><label>Summary<input id='summary'></label><label>Description<textarea id='desc'></textarea></label>
<button onclick="document.getElementById('out').innerText='Issue DEMO-212 created';document.getElementById('form').hidden=true">Create issue</button></div>
<div role='status' id='out'>Waiting.</div><canvas id='canvas' width=350 height=150 role='img' onpointermove="if(event.buttons)this.dataset.dragged='yes'" aria-label='diagram' onclick='document.getElementById("out").innerText="Selected"'></canvas>
<script>document.getElementById("canvas").getContext("2d").fillRect(90,10,35,48)</script></main>"""

EDITOR = """<title>Review</title><main><h1>Review</h1>
<p>Existing body.</p><button onclick="document.querySelector('#editor').hidden=false">Edit page</button>
<section id="editor" hidden>
<div id='body' role='textbox' aria-label='Page content' contenteditable='true' aria-multiline='true'><p>Existing body.</p></div>
<button onclick="document.getElementById('out').innerText='Page published successfully'">Publish</button>
<div role='status' id='out'>Draft</div></section></main>"""


async def scenario(ctx, browsers, data, launches, ocr, vision):
    await ctx.route(JIRA, lambda route: route.fulfill(status=200, content_type="text/html",
                    body=FIXTURE.replace("<title>Review</title>", "<title>Issue dashboard</title>")))
    await browsers.open("smoke", data, smoke.URL, for_agent=True)
    b = browsers.active
    page = ctx.pages[-1]
    await page.set_content("<title>Test</title><main style='width:620px'><h1>Review</h1>"+''.join("<section style='height:300px'><h2>%s</h2><p>Sample section %d repeated for coverage.</p></section>"%("Needle" if i==19 else "Title",i) for i in range(22))+"</main>")
    await page.bring_to_front()
    await asyncio.sleep(.4)
    await b.observe()
    plan = dict(mode="adaptive", terms=["needle"], batch_size=4, offset=0, overlap=20)
    regions = []
    for _ in range(20):
        batch = await b.capture_vision_batch(plan)
        assert not batch["vision_gaps"], batch["vision_gaps"]
        meta = batch["vision_progress"]
        assert 0 < len(batch["vision_tiles"]) <= 4
        regions.extend(meta["regions"])
        plan.update(signature=meta["signature"], offset=plan["offset"] + meta["scanned"])
        if plan["offset"] >= meta["total"]:
            break
    assert len(regions) > 6 and sorted(regions) == list(range(meta["total"])) and regions[0] > 0, regions
    print("PASS - Target-first article coverage", regions)
    edge = EdgeTask("Read, click, hover, drag, expand, search and edit Confluence, create a Jira issue " + smoke.URL,
                    BrowserPreferences(interaction="full"))
    edge.bind(b, lambda: browsers.active)
    async def perform(action, **args):
        panel = edge.report()
        control = next((i for i in panel["controls"] if action in i["actions"]), None)
        assert control, (action,panel["controls"])
        call = dict(action=action, observation=panel["id"], element=control["id"], **args)
        assert edge.preview(call)["operation"]
        updated = await edge.act(**call)
        print("PASS -", action, updated["visible_text"][-48:])
        return updated

    await edge.inspect()
    await perform("scroll", value="up")
    await page.set_content(FIXTURE)
    await asyncio.sleep(.4)
    await edge.inspect()
    await perform("hover")
    await perform("drag", x=200, y=300, to_x=700, to_y=400)
    assert await page.get_attribute("#canvas","data-dragged") == "yes"
    await page.locator("#out").evaluate("e=>e.innerText='Ready for selection'")
    await edge.inspect()
    # Test the physical click using an approved synthetic point and the real Windows crop digest.
    diagram = next(i for i in edge.panel[1]["controls"] if "point" in i["actions"])
    crop = await b.work_control(dict(action="locate", key=diagram["key"],revision=edge.panel[1]["panel_revision"]))
    edge.point = dict(key=diagram["key"], description="test", pixels=crop["pixels"], x=300, y=200)
    await perform("point")
    assert await page.inner_text("#out") == "Selected"
    assert "Hidden facts" in (await perform("expand"))["visible_text"]
    assert "Tab changed" in (await perform("tab"))["visible_text"]
    assert "Search process" in (await perform("search", value="process"))["visible_text"]
    await page.set_content(EDITOR)
    await asyncio.sleep(.4)
    request = edge.reading(smoke.URL)
    request.refresh({"computer_observe"},b.target_url)
    request.record("computer_observe",dict(ok=True,result=await b.observe()),{},browser_url=b.target_url)
    assert request.confirmed
    edge.read_pending = False
    edge.accept_article(request)
    await edge.inspect()
    await perform("begin")
    await perform("append", value=" Appended note.\nNew line.")
    assert await page.inner_text("#body") == "Existing body. Appended note.\nNew line."
    assert "published" in (await perform("submit"))["submission"]["confirmation"]
    await browsers.open("smoke", data, JIRA, for_agent=True)
    page = ctx.pages[-1]
    assert page.url == JIRA and browsers.active.status()["state"] == "agent"
    await page.bring_to_front()
    edge = EdgeTask("Create a Jira issue " + JIRA, BrowserPreferences(interaction="full"))
    edge.bind(browsers.active, lambda: browsers.active)
    await asyncio.sleep(.4)
    await edge.inspect()
    await perform("begin")
    await perform("fill",value="Check invoice")
    assert await page.input_value("#summary") == "Check invoice"
    assert (await perform("submit"))["submission"]["issue_key"] == "DEMO-212"
    assert ctx.pages[0].url == smoke.OTHER


if __name__ == "__main__":
    from unittest.mock import patch
    with patch.object(smoke,"verify",scenario):
        asyncio.run(smoke.main(False,False))
