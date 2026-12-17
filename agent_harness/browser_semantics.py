"""Shared document semantics. Usable inside the isolated Windows helper without the runtime."""
import re
from urllib.parse import urlsplit


TITLE = re.compile(r"^(?:(?:page |article |document |record )?title|headline|give (?:this|your) page a title|"
                   r"(?:文章|页面|文档)?标题)(?:\s*\*|\s*\(required\))?$", re.I)
EDIT = re.compile(r"^(?:(?:edit|modify|revise)(?: (?:this |the )?(?:page|content|article|document|record))?|"
                  r"open (?:the )?editor|编辑(?:(?:此|这个)?(?:页面|文章|内容|文档))?)$", re.I)
SUBMIT = re.compile(r"^(?:(?:publish|update|save)(?: (?:changes|page|article|document|record))?|"
                    r"(?:发布|更新|保存)(?:页面|更改|文档)?)$", re.I)
NAVIGATION = {"tree", "treeitem", "navigation", "complementary", "contentinfo"}
NON_TITLE = re.compile(r"comment|description|suggest|search|password|credential|code|token|secret|"
                       r"address|username|user.name|account|e-?mail|login|name.of|body|rich.text|"
                       r"评论|搜索|建议|描述|口令|正文|登录|邮箱", re.I)


def exact_document(url):
    """An operator may enable a single stable HTTPS document. No credentials, patterns or redirects."""
    try:
        parts = urlsplit(url)
        return bool(parts.scheme == "https" and parts.hostname and parts.port != 0 and parts.username is None
                    and parts.path not in {"", "/"} and not re.search(r"[\x00-\x20\\*?#]", url)
                    and parts.hostname not in {"localhost", "127.0.0.1", "::1"}
                    and not re.search(r"/(?:login|signin|sso|oauth|auth|mfa|account|security|admin)(?:/|$)", parts.path, re.I))
    except ValueError:
        return False


def match_field(name, hints, role, value, expected, *, editable, context, rect, viewport):
    """Compare values locally. Never return the value, a hash, or a location guessed by the model."""
    if (not expected or not editable or role not in {"", "textbox"} or value != expected
            or NON_TITLE.search(hints) or "\n" in value or "\r" in value):
        return ""
    if TITLE.fullmatch(name):
        return "label and current value"
    # An unlabeled field must also have structural evidence. A matching value alone is insufficient.
    if name and name != expected:
        return ""
    left, top, right, bottom = rect
    x, y, end, low = viewport
    if not (left >= x and right <= end and top >= y and bottom <= low and 12 <= bottom-top <= 124):
        return ""
    if re.search(r"(?:^|[ _-])(?:title|headline)(?:[ _-]|$)|标题", hints, re.I):
        return "field metadata and current value"
    if context and top-y < (low-y)*.5 and right-left >= 100:
        return "editor position and current value"
    return ""


def purpose(row):
    actions = set(row.get("reveal_for") or row["actions"])
    if "fill" in actions and TITLE.fullmatch(row["label"]):
        return "title"
    for name in ("append", "fill", "begin", "submit", "menu", "expand", "quick_search", "search", "open_search"):
        if name in actions:
            return name
    return ""


def ready_for(view, expectation):
    """A busy view, an off-screen control or a body arriving before a title cannot finish a wait."""
    if view.get("busy"):
        return False
    if expectation == "results":
        return bool(view.get("links"))
    if expectation == "change":
        return True
    roles = {purpose(row) for row in view["controls"] if row.get("visible", True)}
    return bool(roles.intersection({"title", "fill", "append"})) if expectation == "editor" else expectation in roles


def zone(rect, window):
    x, y, end, low = window
    a, b, c, d = rect
    if end <= x or low <= y:
        return "unknown"
    col = min(2, max(0, int(1.5*(a+c-2*x)/(end-x))))
    row = min(2, max(0, int(1.5*(b+d-2*y)/(low-y))))
    return ("upper", "middle", "lower")[row] + " " + ("left", "center", "right")[col]
