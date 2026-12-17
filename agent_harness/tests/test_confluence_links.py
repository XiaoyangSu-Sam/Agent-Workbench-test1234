"""Explicit first-level article reads, using an offline browser and ordinary chat approvals."""
import pytest

from agent_harness.operational_browser import OperationalBrowsers
from agent_harness.runtime.read_recovery import ReadRecovery
from agent_harness.tests.test_confluence_recovery import PAGE, TOOLS, SamplePage, article, observe
from agent_harness.tests.test_task_recovery import run_chat


PROMPT = "Summarize this page and read the directly linked Confluence pages too: " + PAGE
CHILDREN = [PAGE.replace("218", str(i)) for i in range(219, 223)]
LINKS = [{"url": url, "title": "Guide"} for url in [
    PAGE, PAGE.replace("example.invalid", "other.invalid"),
    "https://example.invalid/wiki/x/short", "https://example.invalid/download/attachments/218/doc.txt",
    CHILDREN[0] + "?ticket=hidden", "https://example.invalid/pages/viewpage.action?pageId=219",
    *CHILDREN,
]]


def test_child_list_survives_manual_handoff_and_does_not_expand_again():
    read = ReadRecovery.for_request("请总结这篇 Confluence 文章，也逐篇读取正文直接链接的文章。" + PAGE, TOOLS, PAGE)
    observe(read, dict(article(), links=LINKS))
    assert read.linked_step(TOOLS, 10) == ("computer_open", {"url": CHILDREN[0]})
    assert not read.confirmed
    read.record("computer_open", {"ok": True, "result": {"state": "manual"}})
    resumed = ReadRecovery.resume_after_input([{"role": "assistant", "_pending_read": read.pending_request()},
                                             {"role": "user", "content": "proceed"}], TOOLS, CHILDREN[0])
    assert resumed.expected_url == CHILDREN[0] and resumed.linked_read["remaining"] == CHILDREN[1:3]
    assert not resumed.confirmed
    resumed.record("computer_observe", {"ok": False, "error": {"code": "browser_access_denied", "message": "Denied"}})
    assert resumed.blocked and not resumed.confirmed and not resumed.linked_step(TOOLS, 10)


def test_links_are_opt_in_and_budget_gaps_are_visible():
    for prompt in ["Read this page: ", "Do not read the directly linked Confluence pages too. Summarize "]:
        read = ReadRecovery.for_request(prompt + PAGE, TOOLS, PAGE)
        assert not read.linked_read
    read = ReadRecovery.for_request(PROMPT, TOOLS, PAGE)
    observe(read, dict(article(), links=LINKS))
    assert not read.linked_step(TOOLS, 2)
    assert "budget" in read.answer_with_source("Summary")


def test_link_only_hub_requires_a_linked_request():
    for prompt, follow in [(PROMPT, True), ("Summarize this page: " + PAGE, False)]:
        read = ReadRecovery.for_request(prompt, TOOLS, PAGE)
        observe(read, None, confluence_index={"title": "Index", "links": LINKS})
        assert not read.confirmed
        assert bool(read.linked_step(TOOLS, 10)) is follow


@pytest.mark.parametrize("decline", [False, True])
def test_direct_links_use_separate_approvals_and_never_follow_grandchildren(settings, skills, monkeypatch, decline):
    approved, visited = [], []

    class Page(SamplePage):
        async def observe(self, cursor=0):
            visited.append(self.url)
            body = article("Verified article " + self.url.split("/pages/")[1].split("/")[0],
                           gaps=["A diagram is unavailable."] if self.url == CHILDREN[1] else [])
            body["links"] = LINKS if self.url == PAGE else [{"url": CHILDREN[3], "title": "Grandchild"}]
            return {"url": self.url, "confluence_page": body}

    def approve(args):
        approved.append(args["url"])
        return not decline or args["url"] != CHILDREN[0]

    monkeypatch.setattr(OperationalBrowsers, "make_session", lambda self, *args: Page(*args))
    run, reply, _ = run_chat(settings, skills, PROMPT, [
        ("computer_open", {"url": PAGE}), ("computer_observe", {}), "Done."], approve=approve)
    if decline:
        assert run["status"] != "completed" and approved == [PAGE, CHILDREN[0]] and visited == [PAGE]
    else:
        assert run["status"] == "completed", (run.get("error"), reply)
        assert approved == visited == [PAGE, *CHILDREN[:3]]
        assert all(url in reply for url in visited) and CHILDREN[3] not in reply
        assert "diagram" in reply and "first three" in reply and "Partial" in reply
