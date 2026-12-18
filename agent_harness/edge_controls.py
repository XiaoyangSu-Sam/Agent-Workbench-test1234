"""Closed set of operations on observed work-profile controls. No script or arbitrary key execution."""
import re
from urllib.parse import urlsplit

if __package__:
    from .browser_semantics import EDIT, SUBMIT, TITLE
    from .browser_targets import confluence_id, editor_id, product
else:
    from browser_semantics import EDIT, SUBMIT, TITLE
    from browser_targets import confluence_id, editor_id, product

PROTECTED = re.compile(r"password|passcode|authentication|credential|login|sign[- ]?(?:in|out)|log[- ]?(?:in|out)|"
                       r"two.factor|one.time|verification code|secret|token|\botp\b|mfa|access key|delete|remove|discard|"
                       r"archive|permission|share|invite|billing|upload|attachment|payment|unsubscribe|"
                       r"密码|口令|密钥|登录|验证码|权限|删除|移除|分享|邀请|归档|附件|支付", re.I)
SAFE = {"expand", "tab", "reveal", "zoom", "scroll"}
HISTORY = re.compile(r"(?:page |version |view )?history|page versions|版本历史|页面历史|历史记录", re.I)
WRITE = {"begin", "fill", "append", "select", "submit"}
POINTER = {"hover", "point", "drag"}
SEARCH = {"search", "quick_search", "open_search"}
VISUAL = {"visual_compare", "visual_locate", "visual_click"}
NAVIGATION = SAFE | {"menu", "history", "disclose"}
ACTIONS = sorted(NAVIGATION | WRITE | POINTER | SEARCH | VISUAL | {"locate"})


def disclosure(kind, role, name, hint, collapsed, supports_expand, link):
    """Offer a native disclosure by capability, even with an unfamiliar caption."""
    return (kind in {50000, 50011} and role in {"", "button", "menuitem", "summary"}
            and supports_expand is True and collapsed == 0 and bool(name.strip())
            and not link and not PROTECTED.search(name + " " + hint))
SUCCESS = re.compile(r"(?:(?:successfully )?(?:created|published|saved|updated)\b|"
                     r"\b(?:issue|ticket|page|comment)\b.{0,70}\b(?:created|published|saved|updated|added)\b|"
                     r"已创建|创建成功|已发布|发布成功|已保存|评论成功)", re.I)


def portal(url):
    p = urlsplit(url)
    return bool(product(url) and re.fullmatch(
        r"/(?:(?:jira|wiki|confluence)/?)?(?:(?:search|home|projects|dashboard|your-work|issues|spaces)(?:/[\w.-]+)*"
        r"|(?:software|servicedesk)/projects(?:/[\w.-]+)*|secure/(?:Dashboard|CreateIssue!default|CreateIssue|RapidBoard)\.jspa|"
        r"pages/(?:createpage|editpage)\.action|dosearchsite\.action|spaces/[\w.-]+/pages/edit(?:-v2)?/\d+)?/?",
        p.path, re.I))


def action_label(name):
    """Remove only known shortcut hints. Keep the complete label in the approval preview."""
    name = " ".join(name.split())
    edit = re.sub(r"\s*(?:[\[(（](?:keyboard )?shortcut\s*:?\s*e[\])）]|\s+e)$", "", name, flags=re.I)
    if EDIT.fullmatch(edit):
        return edit
    return re.sub(r"\s*[\[(（](?:e|/|ctrl\s*\+\s*(?:enter|k|s)|⌘\s*enter)[\])）]$", "", name.strip(), flags=re.I).strip()


def page_edit_evidence(address, name, hint, link):
    """Only a neutral icon can borrow an Edit label. Contradictory named controls stay inert."""
    title = action_label(name)
    neutral = not name or re.fullmatch(r"(?:pencil|edit)(?: icon)?", title, re.I)
    if not neutral and not EDIT.fullmatch(title):
        return ""
    if PROTECTED.search(hint) or re.search(r"comment|profile|section|attachment|inline|history|copy link", hint, re.I):
        return "conflict"
    if link and not link.startswith("#"):
        source, dest = urlsplit(address), urlsplit(link)
        if dest.scheme != "https" or dest.netloc != source.netloc or dest.username is not None:
            return "conflict"
        if editor_id(link):
            return "same-page editor link" if editor_id(link) == confluence_id(address) else "conflict"
        if dest.path != source.path or dest.query != source.query:
            return "conflict"
    if neutral and EDIT.fullmatch(action_label(hint)):
        return "Edit tooltip"
    return ""


def article_container(role, name, automation_id):
    return (role in {"main", "article"}
            or automation_id in {"main-content", "wiki-content", "content-body", "page-content"}
            or role == "region" and bool(re.fullmatch(
                r"(?:page|article) (?:body|content)|页面内容|文章正文", name, re.I)))


def classify(kind, role, name, expanded, inside, application):
    """Treat ambiguous buttons as inert. Authority comes from the task and the approval, never a page label."""
    if PROTECTED.search(name):
        return []
    label = action_label(name)
    if role in {"searchbox", "textbox", "combobox"} or kind in (50003, 50004):
        if TITLE.fullmatch(label):
            return ["fill"]
        if role == "searchbox" or re.match(r"^(?:quick )?(?:search|find|搜索|查找)", label, re.I):
            return ["quick_search", "search"] if application == "confluence" else ["search"]
        if re.match(r"^(?:project|issue type|work type|priority|component|space|parent|项目|类型|优先级|空间)", label, re.I):
            return ["select"]
        if re.match(r"^(?:summary|title|description|comment|content|body|page title|give (?:this|your) page a title|page content|editor|rich text|"
                    r"add a comment|write a comment|what needs to be done|摘要|标题|描述|正文|内容|评论|编辑器)", label, re.I):
            return ["append"] if (re.search(r"body|page content|editor|正文|编辑器", label, re.I)
                                  or application == "confluence" and re.match(r"content|rich text|内容", label, re.I)) else ["fill"]
        return []
    if role == "option" and kind == 50007 and label:
        return ["select"]
    if role == "tab" or kind == 50019:
        return ["tab"] if label else []
    if kind == 50006 or role in {"img", "graphics-document"}:
        return ["hover", "reveal", "locate", "point", "drag"] if inside else []
    if kind not in (50000, 50005, 50011, 50031) and role not in {"button", "link", "menuitem", "summary"}:
        return []
    if re.fullmatch(r"(?:open |quick )?search(?: confluence| jira| in confluence)?|搜索(?: Confluence)?|查找", label, re.I):
        return ["open_search"]
    if application and re.fullmatch(
            r"more (?:actions|options|page actions)|page (?:actions|options|tools)|更多(?:操作|选项)|页面操作", label, re.I):
        return ["menu"]
    if HISTORY.fullmatch(label):
        return ["history"]
    if re.fullmatch(r"zoom (?:in|out)|fit (?:to )?(?:width|screen|page)|放大|缩小|适应宽度", label, re.I):
        return ["zoom"]
    if application and EDIT.fullmatch(label):
        return ["begin"]
    if application and re.fullmatch(r"create(?: issue| work item| page)?|new (?:issue|page)|"
                                    r"add (?:a )?comment|comment|创建(?:工单|页面)?|添加评论|评论", label, re.I):
        return ["begin", "submit"] if re.fullmatch(r"create(?: issue| work item| page)?|comment|创建(?:工单|页面)?|评论", label, re.I) else ["begin"]
    if application and (SUBMIT.fullmatch(label) or re.fullmatch(r"post(?: comment)?|submit|提交|发表评论", label, re.I)):
        return ["submit"]
    if inside and (expanded == 0 and role == "summary" or
                   re.fullmatch(r"expand(?: all| section)?|show (?:more|details)|展开(?:全部)?|显示更多", label, re.I)):
        return ["expand"]
    if inside and kind == 50005:
        return ["hover", "reveal"]
    return []
