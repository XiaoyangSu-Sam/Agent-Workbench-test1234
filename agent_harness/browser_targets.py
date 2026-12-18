"""Site and item identity checks used by both the server and the isolated Edge reader."""
import re
from urllib.parse import parse_qs, unquote_plus, urlsplit


SIGN_IN_FAILURE = re.compile(
    r"^\s*(?:(?:sso |single sign[- ]on )?(?:login|log in|sign[- ]?in|authentication|sso) "
    r"(?:failed|failure|error)|we (?:couldn['’]t|could not) (?:sign|log) you in|(?:SSO\s*)?(?:登录失败|认证失败))",
    re.I,
)


def page_parts(url):
    try:
        return urlsplit(url)
    except ValueError:
        return urlsplit("")


def jira_key(url):
    path = page_parts(url).path
    match = re.search(r"/(?:browse|issues)/([A-Z][A-Z0-9_]*-[1-9][0-9]*)(?:/|$)", path, re.I)
    return match.group(1).upper() if match else ""


def confluence_id(url):
    parts = page_parts(url)
    match = re.search(r"/spaces/[^/]+/pages/([0-9]+)(?:/|$)", parts.path)
    if match:
        return match.group(1)
    if parts.path.endswith("/viewpage.action"):
        values = parse_qs(parts.query, keep_blank_values=True).get("pageId", [])
        if len(values) == 1 and re.fullmatch(r"[0-9]+", values[0]):
            return values[0]
    return ""


def editor_id(url):
    """An editor is a transition for a particular page, never article evidence."""
    parts = page_parts(url)
    match = re.search(r"/spaces/[^/]+/pages/edit(?:-v2)?/([0-9]+)/?$", parts.path)
    if match:
        return match[1]
    if parts.path.endswith("/pages/editpage.action"):
        values = parse_qs(parts.query, keep_blank_values=True).get("pageId", [])
        if len(values) == 1 and re.fullmatch(r"[0-9]+", values[0]):
            return values[0]
    return ""


def is_short_link(url):
    parts = page_parts(url)
    return bool(re.search(r"/(?:wiki|confluence)/x/[\w-]+/?$", parts.path)
                or (re.match(r"^(?:confluence|wiki)(?:[.-]|$)", parts.hostname or "")
                    and re.fullmatch(r"/x/[\w-]+/?", parts.path)))


def space_home(url):
    path = page_parts(url).path
    match = re.search(r"/(?:display/([^/]+)|spaces/([^/]+)/overview)/?$", path)
    return (match[1] or match[2]) if match else ""


def is_confluence(url):
    parts = page_parts(url)
    if confluence_id(url) or is_short_link(url):
        return True
    # Legacy paths like /display/room/2 also occur in unrelated products.
    known = ((parts.hostname or "").split(".")[0] in {"wiki", "confluence"}
             or (parts.hostname or "").endswith(".atlassian.net")
             or re.match(r"^/(?:wiki|confluence)/", parts.path, re.I))
    return bool(known and (space_home(url) or re.search(r"/display/[^/]+/[^/]+/?$", parts.path)))


def product(url):
    """Use product-specific routes or an established site, never general words in a URL."""
    p = page_parts(url)
    if p.scheme != "https" or not p.hostname or p.username is not None:
        return ""
    if jira_key(url):
        return "jira"
    if is_confluence(url) or editor_id(url):
        return "confluence"
    prefix = p.hostname.split(".")[0]
    if prefix in {"confluence", "jira"} and re.fullmatch(
            r"/(?:(?:search|home|projects|dashboard|your-work|issues|spaces)(?:/[\w.-]+)*|dosearchsite\.action)?/?",
            p.path, re.I):
        return prefix
    if re.fullmatch(r"/(?:wiki|confluence)(?:/(?:search|home|spaces(?:/[\w.-]+)*|"
                    r"pages/(?:editpage|createpage)\.action|dosearchsite\.action))?/?", p.path, re.I):
        return "confluence"
    if (re.match(r"^/jira(?:/|$)", p.path, re.I)
            or re.fullmatch(r"/secure/(?:Dashboard|CreateIssue!default|CreateIssue|RapidBoard)\.jspa", p.path, re.I)
            or (p.hostname.endswith(".atlassian.net") and re.match(r"^/(?:projects|issues|secure)(?:/|$)", p.path))):
        return "jira"
    return ""


def confluence_landing(expected, observed):
    if space := space_home(expected):
        return space == space_home(observed)
    expected_id, actual_id = confluence_id(expected), confluence_id(observed)
    if expected_id:
        return expected_id == actual_id
    original, actual = page_parts(expected).path, page_parts(observed).path
    legacy = re.search(r"/display/([^/]+)/([^/]+)/?$", original)
    if legacy:
        if actual.rstrip("/") == original.rstrip("/"):
            return True
        canonical = re.search(r"/spaces/([^/]+)/pages/\d+/([^/]+)/?$", actual)
        return bool(canonical and tuple(map(unquote_plus, legacy.groups())) == tuple(map(unquote_plus, canonical.groups())))
    return bool(is_confluence(expected) and (actual_id or re.search(r"/display/[^/]+/[^/]+/?$", actual)))
