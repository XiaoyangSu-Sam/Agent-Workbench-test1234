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
    return bool(confluence_id(url) or is_short_link(url) or space_home(url)
                or re.search(r"/display/[^/]+/[^/]+/?$", page_parts(url).path))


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
