"""Bounded, read-only evidence shared by the Windows and DOM Confluence readers."""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from heapq import nlargest
import re
from urllib.parse import urlsplit, urlunsplit

from .browser_targets import confluence_id, is_confluence
from .errors import HarnessError


CHUNK_CHARS = 4200
MAX_CHARS = 240_000
article_terms = ContextVar("article_terms", default=())
_VISIBLE_URL = re.compile(r"""https?://[^\s<>"']+""", re.I)


def clean_visible_text(value):
    def clean(match):
        try:
            address = match[0]
            url = urlsplit(address)
            query = ""
            if url.path.endswith("/viewpage.action") and (page_id := confluence_id(address)):
                query = "pageId=" + page_id
            return urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], url.path, query, ""))
        except ValueError:
            return "[invalid link]"
    return _VISIBLE_URL.sub(clean, value)


def article_link(source, address, title):
    """Keep only same-site article identities, never a query string supplied by page content."""
    try:
        url, base = urlsplit(address), urlsplit(source)
        if (not title or not url.hostname or url.username is not None or not is_confluence(address)
                or (url.scheme, url.hostname, url.port) != (base.scheme, base.hostname, base.port)
                or re.search(r"[\x00-\x20\\]", address) or len(address) > 1024):
            return None
        query = ""
        if url.path.endswith("/viewpage.action"):
            if not (page_id := confluence_id(address)):
                return None
            query = "pageId=" + page_id
        return {"title": clean_visible_text(title)[:200], "url": urlunsplit((url.scheme, url.netloc, url.path, query, ""))}
    except ValueError:
        return None


@contextmanager
def focus_article(terms):
    token = article_terms.set(tuple(terms))
    try:
        yield
    finally:
        article_terms.reset(token)


def focus_passages(text, terms):
    """Index the whole verified body before the first chunk, independently of the text cursor."""
    if not terms or len(text) <= CHUNK_CHARS:
        return []
    def candidates():
        heading = ""
        for match in re.finditer(r"[^\n]{1,400}", text):
            value = match[0]
            if value.startswith("#"):
                heading = value.lstrip("# ")[:140]
            folded = value.casefold()
            score = sum(t in folded for t in terms)
            if score:
                yield score, -match.start(), heading
    return [{"offset":-pos, "heading":heading, "excerpt":text[-pos:420-pos]}
            for _,pos,heading in nlargest(5, candidates())]


def page_chunk(title, text, cursor=0, *, gaps=(), links=()):
    title, text = clean_visible_text(title), clean_visible_text(text)
    gaps = list(dict.fromkeys(gaps))
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS]
        gaps.append("The article exceeded the text limit.")
    if type(cursor) is not int or cursor < 0 or (cursor and cursor >= len(text)):
        raise HarnessError("browser_target_mismatch", "Restart this article at cursor 0.", "browser")
    end = min(len(text), cursor + CHUNK_CHARS)
    if end < len(text) and (split := text.rfind("\n", cursor + CHUNK_CHARS // 2, end)) != -1:
        end = split + 1
    return {
        "title": title[:300], "text": text[cursor:end], "cursor": cursor,
        "length": len(text),
        **({"outline": outline(text)} if not cursor else {}),
        "next_cursor": end if end < len(text) else None, "partial": bool(gaps), "gaps": gaps,
        "links": list(links)[:32] if not cursor else [],
        "revision": sha256(text.encode("utf-8")).hexdigest()[:24],
    }


def outline(text):
    headings = [{"title": m[2].strip()[:160], "level": len(m[1]), "offset": m.start()}
                for m in re.finditer(r"^(#{1,6})\s+(.+)$", text, re.M)]
    return {"sections": len(headings), "headings": headings[:80],
            "matches": focus_passages(text, article_terms.get()),
            "table_rows": sum(" | " in line for line in text.splitlines()),
            "image_labels": text.count("[Image] ") + text.count("[Image OCR] ")}


def article_index(title, links, gaps):
    """A verified link list can seed an explicit linked read, never a body summary."""
    if not title or not links or any("boundary" in gap for gap in gaps):
        return None
    return {"title": clean_visible_text(title)[:300], "links": list(links)[:32], "gaps": list(gaps)}


def accessible_article(view, cursor):
    """Require prose or table/list data. A title, outline or link collection alone is insufficient."""
    rows = view.get("rows") or []
    heading = next((r for r in rows if r["kind"] == "heading" and r.get("level") == 1), None)
    title = (heading or {}).get("name") or view.get("title", "")
    if not title or re.match(r"^\s*(?:(?:sign in|log in|verify your identity|loading)\b|登录|登入|身份验证|加载中)", title, re.I):
        return {}
    lines, links = [], {}
    substance = False
    for row in rows:
        kind, value = row["kind"], row["name"].strip()
        if (not value or row is heading or (kind == "text" and value == title)
                or re.fullmatch(r"(?:loading[. …]*|加载中[. …]*)", value, re.I)):
            continue
        if kind in {"text", "table_row", "list_item", "ocr"}:
            substance = True
        if kind == "heading":
            lines.append("#" * (row.get("level") or 2) + " " + value)
        elif kind in {"text", "link", "table_row", "list_item", "ocr", "image"}:
            lines.append(value)
    for row in rows:
        if row["kind"] == "link" and (item := article_link(view["url"], row.get("url", ""), row["name"])):
            links[item["url"]] = item
    for link in view.get("links", ()):
        if item := article_link(view["url"], link.get("url", ""), link.get("title", "")):
            links[item["url"]] = item
    if not substance:
        index = article_index(title, list(links.values()), view.get("gaps", ()))
        return {"confluence_index": index} if index else {}
    return {"confluence_page": page_chunk(title, "\n".join(lines), cursor, gaps=view.get("gaps", ()),
                                          links=links.values())}
