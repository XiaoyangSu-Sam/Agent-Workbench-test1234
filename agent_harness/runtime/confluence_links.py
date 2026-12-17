"""Operator-requested reading lists and bounded same-site investigations."""
import re

from ..browser_targets import confluence_id, confluence_landing, page_parts
from ..confluence_reader import article_link
from ..article_plan import keywords


_FOLLOW = re.compile(
    r"\b(?:and|also|then)\s+(?:also\s+)?read (?:the )?directly linked (?:Confluence )?(?:pages|articles)\b"
    r"|\bread the directly linked Confluence pages too\b"
    r"|(?:也|并|再)(?:逐篇|依次)?(?:读取|阅读)正文(?:中)?直接链接的(?:文章|页面)", re.I)
_NEGATIVE = re.compile(r"\b(?:not|don['’]t|never|avoid|skip|only|without)\b|不要|无需|不用|禁止|别读|仅需|只读", re.I)
_ARTICLE = re.compile(r"/(?:spaces/[^/]+/pages/\d+(?:/[^/]+)?|display/[^/]+/[^/]+|pages/viewpage\.action)/?$")


def linked_request(wording):
    if re.search(r"\b(?:related|connected|relevant|linked) (?:confluence )?(?:documents|pages|articles)\b|"
                 r"(?:关联|相关|链接的)(?:文档|页面|文章)", wording, re.I) and not _NEGATIVE.search(wording) and (
            re.search(r"investigate|research|explore|follow|related|recursiv|调查|关联|相关|递归|追踪", wording, re.I)
            and not _FOLLOW.search(wording)):
        return {"pages": [], "remaining": [], "investigate": True, "depths": {}, "terms": keywords(wording)}
    if _FOLLOW.search(wording) and not _NEGATIVE.search(wording):
        return {"pages": [], "remaining": []}


def root_links(source, *, investigation=None):
    targets = []
    for row in source.get("links", ()):
        link = article_link(source["url"], row.get("url", ""), row.get("title", ""))
        if not link:
            continue
        url = link["url"]
        path = page_parts(url).path
        if (not _ARTICLE.search(path) or re.search(r"/(?:x|download|attachments?)(?:/|$)|%2f|%5c|%2e|\.\.", path, re.I)
                or (not confluence_id(url) and "/display/" not in path)):
            continue
        if any(confluence_landing(url, seen) or confluence_landing(seen, url) for seen in [source["url"], *targets]):
            continue
        targets.append(url)
    if investigation is not None:
        return targets
    if len(targets) > 3:
        source["gaps"].append("Only the first three eligible direct links were selected.")
    if not targets:
        source["gaps"].append("No eligible direct article links were verified.")
    return targets[:3]


def extend_investigation(state, source):
    current = source["url"]
    depth = state["depths"].get(current, 0)
    known = [current, *state["depths"], *(p["url"] for p in state["pages"])]
    labels = {i.get("url"): i.get("title", "") for i in source.get("links", ())}
    candidates = root_links(source, investigation=state)
    def score(url):
        label = (labels.get(url, "") + " " + url).casefold()
        return sum(term in label for term in state["terms"])
    for url in sorted(candidates, key=score, reverse=True):
        if any(confluence_landing(url, prev) or confluence_landing(prev, url) for prev in known):
            continue
        if depth >= state.get("max_depth", 2) or 1 + len(state["depths"]) >= state.get("max_pages", 8):
            source["gaps"].append("The investigation reached the configured page or depth limit.")
            break
        state["depths"][url] = depth + 1
        state["remaining"].append(url)
        known.append(url)
    if not state["pages"] and not state["remaining"]:
        source["gaps"].append("No eligible related article links were verified.")


def linked_answer(pages, text, investigation=False):
    if not text or re.fullmatch(r"(?:ok|done|completed|finished|success)[.!\s]*", text.strip(), re.I):
        text = "Observed excerpts\n\n" + "\n\n".join(p["excerpt"] for p in pages)
    rows = []
    for n, page in enumerate(pages):
        label = "Original page" if n == 0 else f"Linked page {n}"
        detail = " ".join(dict.fromkeys(page["gaps"])) or "Article text read."
        rows.append(f"- [{label}]({page['url']}) — {detail}")
    scope = "**Partial read.** " if any(p["gaps"] for p in pages) else ""
    title = "Verified investigation sources" if investigation else "Verified sources, one level of links"
    return text + "\n\n" + scope + title + "\n\n" + "\n".join(rows)
