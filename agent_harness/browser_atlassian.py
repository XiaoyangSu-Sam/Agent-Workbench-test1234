"""Read an issue, section or article in the approved browser tab."""
import asyncio
import re
from pathlib import Path

from .browser_targets import confluence_id, confluence_landing, is_confluence, jira_key, page_parts
from .confluence_reader import MAX_CHARS, article_index, article_link, clean_visible_text, page_chunk
from .errors import HarnessError


_VIEW = "(" + Path(__file__).with_name("atlassian_view.js").read_text(encoding="utf-8") + ")"


def check_barrier(view):
    # Only the page heading or an alert can establish an access barrier. A passage may discuss these terms.
    title, alert = view.pop("title"), view.pop("alert")
    banners = (alert,) if view.get("jira_issue") or view.get("section") else (title, alert)
    for banner in banners:
        if not banner:
            continue
        denied = (r"(?:access denied|forbidden|not permitted|restricted page|you are not permitted"
                  r"|(?:(?:looks like )?you (?:do not|don't|don’t) have (?:permission|access))"
                  r"|you need (?:access|permission)|(?:你|您)?(?:没有权限|无权访问|没有访问权限).*|访问被拒绝)")
        missing = (r"(?:(?:page|issue|item) (?:not found|does(?:n.t| not) exist)|(?:we )?(?:could not|couldn.t) find (?:that|this|the) (?:issue|page)"
                   r"|(?:找不到|未找到)(?:该|此)?页面.*|页面不存在)")
        if not re.match(rf"^(?:403\s*[-:–]?\s*|404\s*[-:–]?\s*)?(?:{denied}|{missing})(?:\b|$)", banner, re.I):
            continue
        notice = clean_visible_text(f"{banner} {view['detail']}")
        if re.search(r"\bor\b", notice, re.I) and re.search(r"permission|access", notice, re.I):
            code = "browser_item_unavailable"
        elif re.search(denied, banner, re.I):
            code = "browser_access_denied"
        else:
            code = "browser_item_not_found"
        raise HarnessError(code, f"Edge displayed: {notice.strip()}", "browser")
    view.pop("detail")


def has_jira_fields(item, fields):
    return bool(item and all(
        (item.get("description_state") == "empty" or
         (item.get("description_state") == "present" and item.get("description")))
        if field == "description" else item.get(field) for field in fields
    ))


async def read_atlassian(page, key, heading, *, wait, jira_fields=(), guard=None, cursor=0):
    deadline = asyncio.get_running_loop().time() + 2.5
    page_url = page.url if not (key or heading) and is_confluence(page.url) else None
    address = page_parts(page_url)._replace(query="", fragment="").geturl() if page_url else None
    args = {"key": key, "heading": heading, "pageURL": address,
            "pageId": confluence_id(page_url) if page_url else "", "maxChars": MAX_CHARS}
    previous = None
    while True:
        if guard:
            await guard()
        view = await page.evaluate(_VIEW, args)
        if page_url and (view.get("changed") or page.url != page_url):
            raise HarnessError("computer_use_blocked", "The page changed during the read. Request a fresh observation.",
                               "browser")
        check_barrier(view)
        article = view.pop("article", None)
        index = view.pop("index", None)
        if page_url:
            ready = article and article == previous
        else:
            ready = has_jira_fields(view.get("jira_issue"), jira_fields) if key else view.get("section") or not heading
        if not wait or (ready and not view["busy"]) or asyncio.get_running_loop().time() >= deadline:
            if index and not view["busy"]:
                links = [item for link in index["links"] if (item := article_link(page_url, link["url"], link["title"]))]
                if hub := article_index(index["title"], links, view.get("gaps", ())):
                    view["confluence_index"] = hub
            if article:
                if view["busy"] or (wait and not ready):
                    article["gaps"].append("The article was still loading or changing.")
                article["links"] = [item for link in article["links"]
                                    if (item := article_link(page_url, link["url"], link["title"]))]
                view["confluence_page"] = page_chunk(**article, cursor=cursor)
            return view
        previous = article
        await asyncio.sleep(0.15)
