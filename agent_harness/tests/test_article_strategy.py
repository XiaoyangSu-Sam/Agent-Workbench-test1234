"""Page planning, transport budgets, resume and link scope."""
import asyncio
import pytest

from agent_harness.article_plan import starts, window, keywords
from agent_harness.config import BrowserPreferences
from agent_harness.runtime.confluence_links import linked_request, extend_investigation
from agent_harness.runtime.confluence_vision import ArticleVision
from agent_harness.tests.test_confluence_vision import Article, PAGE, PNG, CONFIG, FLOW, article
from agent_harness.tests.test_confluence_dom import render as render
from agent_harness.tests.test_confluence_dom_vision import session


class LongPage(Article):
    async def capture_vision_batch(self, options):
        self.captures += 1
        regions, meta = window([(0,i*100,100,100) for i in range(13)],[(25,1030,5)],options)
        meta.update(regions=[i for i,_ in regions],scanned=len(regions))
        return dict(vision_tiles=[PNG]*len(regions),vision_gaps=[],vision_progress=meta)


def scan(browser, *, resume=False, maximum=0, remaining=20, approve=True, fail=0):
    requests = []
    class Client:
        def __init__(self, config):
            pass
        async def complete(self, messages, schemas, emit, tools=True):
            assert not schemas and not tools
            requests.append(messages[-1]["content"][0]["text"])
            if len(requests)==fail:
                raise TimeoutError()
            return dict(content=FLOW)
    async def run():
        options=BrowserPreferences(batch_size=4,max_images=maximum)
        reader=ArticleVision(options,"investigate approval",resume)
        async def allow(ident,name,args):
            assert args["batch_size"]==4
            return approve
        async def emit(kind,data):
            assert PNG not in str(data)
        result=dict(url=PAGE,confluence_page={**article(),"revision":"stable"})
        await reader.read(result,expected_url=PAGE,browser=browser,current=lambda:browser,config=CONFIG,
                          factory=Client,approve=allow,call_id="view",check_current=lambda:None,
                          claim_step=None,remaining=remaining,emit=emit)
        assert PNG not in str(result)
        return result["visual_evidence"],requests
    return asyncio.run(run())


def test_more_than_six_and_no_duplicates(tmp_path):
    b=LongPage("test",tmp_path,PAGE)
    evidence,requests=scan(b)
    assert "region 11 of 13" in requests[0]
    assert evidence["tiles_read"]==len(requests)==13 and len(set(requests))==13
    assert evidence["coverage"]==dict(regions=13,scanned=13,batches=4,requests=13,resumable=False)


@pytest.mark.parametrize("fail,done",[(0,5),(3,2)])
def test_continue_from_first_unsent_region(tmp_path,fail,done):
    b=LongPage("test",tmp_path,PAGE)
    partial,first=scan(b,maximum=5,fail=fail)
    assert partial["coverage"]["resumable"] and PNG not in str(b.vision_checkpoint)
    assert partial["coverage"]["scanned"]==done
    evidence,second=scan(b,resume=True)
    assert len(set(first[:done]+second))==13 and len(second)==13-done and evidence["tiles_read"]==13
    assert not b.vision_checkpoint


def test_decline_and_changed_navigation(tmp_path):
    b=LongPage("test",tmp_path,PAGE)
    assert scan(b,approve=False)[0]["status"]=="declined" and b.captures==0
    assert scan(b,remaining=2)[0]["coverage"]["scanned"]==2
    b.navigation+=1
    assert len(scan(b,resume=True)[1])==13


def test_focus_passages_do_not_advance_or_leak_between_reads():
    from agent_harness.confluence_reader import focus_article, page_chunk
    text = "Overview\n" * 800 + "## Escalation\nApproval requires both units."
    with focus_article(["approval"]):
        first = page_chunk("Manual", text)
    assert first["next_cursor"] == len(first["text"]) < first["outline"]["matches"][0]["offset"]
    assert first["outline"]["matches"][0]["heading"] == "Escalation"
    assert page_chunk("Manual",text)["outline"]["matches"] == []


def test_planning_handles_overlap_new_layout_and_chinese():
    assert "审批" in keywords("查看审批流程图")
    assert starts(220,100,20)==[0,80,120]
    with pytest.raises(ValueError):
        window([(0,0,1,1)],[],{"signature":"old"})


def test_related_pages_prioritize_filter_and_bound():
    request=linked_request("Investigate related articles for approval")
    request.update(max_depth=2,max_pages=3)
    child=lambda n: PAGE.replace("218",str(n))
    def source(n, pairs):
        return dict(url=child(n),gaps=[],links=[dict(url=url,title=title) for url,title in pairs])
    root=source(218,[(child(220),"Routine"),(child(219),"Approval"),(child(221).replace("example","bad"),"Approval")])
    extend_investigation(request,root)
    assert request["remaining"]==[child(219),child(220)]
    request["pages"].append(root)
    article=source(219,[(PAGE,"Back"),(child(222),"Approval")])
    extend_investigation(request,article)
    assert len(request["remaining"])==2 and "limit" in str(article["gaps"])


def test_investigation_reads_children_and_grandchild_once(settings,skills,monkeypatch):
    from agent_harness.operational_browser import OperationalBrowsers
    from agent_harness.tests.test_task_recovery import run_chat
    from agent_harness.tests.test_confluence_recovery import SamplePage

    a, b, c, d = [PAGE.replace("218", str(n)) for n in range(219,223)]
    graph = {PAGE:[(a,"Overview"),(b,"Approval")], a:[(PAGE,"Loop"),(c,"Shared")],
             b:[(c,"Details")], c:[(d,"Beyond limit")]}
    visited, approvals = [], []
    class Page(SamplePage):
        async def observe(self,cursor=0):
            visited.append(self.url)
            body = article("Rules for release")
            body["links"] = [dict(url=u,title=t) for u,t in graph[self.url]]
            return dict(url=self.url,confluence_page=body)

    monkeypatch.setattr(OperationalBrowsers,"make_session",lambda _,*args: Page(*args))
    run, reply, _ = run_chat(settings,skills,"Investigate related articles about approval "+PAGE,[
        ("computer_open",dict(url=PAGE)),("computer_observe",{}),"I reviewed the rules."],
        approve=lambda args: approvals.append(args["url"]) or True)
    assert run["status"]=="completed", (run.get("error"), reply)
    assert visited==approvals==[PAGE,b,a,c]
    assert all(url in reply for url in visited) and d not in reply and "limit" in reply


def test_rendered_article_plan_finds_late_heading_and_continues(render,tmp_path):
    async def scenario(page):
        await page.set_content("<title>Guide</title><main style='width:600px'><h1>Guide</h1>"
                               + "<p style='height:300px'>Notes</p>"*16+"<h2>Approval</h2><p>Final</p></main>")
        browser=session(page,tmp_path)
        await browser.observe()
        plan=dict(terms=["approval"],mode="adaptive",batch_size=4,offset=0,overlap=20)
        seen=[]
        for _ in range(10):
            batch=await browser.capture_vision_batch(plan)
            meta=batch["vision_progress"]
            assert 0<len(batch["vision_tiles"])<=4
            seen.extend(meta["regions"])
            plan.update(signature=meta["signature"],offset=plan["offset"]+meta["scanned"])
            if plan["offset"]>=meta["total"]:
                break
        assert len(seen)>6 and seen[0]>0 and sorted(seen)==list(range(meta["total"]))
    render(scenario)
