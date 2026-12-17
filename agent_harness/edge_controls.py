"""Closed set of operations on observed work-profile controls. No script or arbitrary key execution."""
import re
from urllib.parse import urlsplit

if __package__:
    from .browser_targets import is_confluence, jira_key
else:
    from browser_targets import is_confluence, jira_key

PROTECTED = re.compile(r"password|passcode|authentication|credential|login|sign[- ]?(?:in|out)|log[- ]?(?:in|out)|"
                       r"two.factor|one.time|verification code|secret|token|\botp\b|mfa|access key|delete|remove|discard|"
                       r"archive|permission|share|invite|billing|upload|attachment|payment|unsubscribe|"
                       r"密码|口令|密钥|登录|验证码|权限|删除|移除|分享|邀请|归档|附件|支付", re.I)
SAFE = {"expand", "tab", "reveal", "zoom", "history", "scroll"}
WRITE = {"begin", "fill", "append", "select", "submit"}
POINTER = {"hover", "point", "drag"}
ACTIONS = sorted(SAFE | WRITE | POINTER | {"search", "open_search", "locate"})
SUCCESS = re.compile(r"(?:(?:successfully )?(?:created|published|saved|updated)\b|"
                     r"\b(?:issue|ticket|page|comment)\b.{0,70}\b(?:created|published|saved|updated|added)\b|"
                     r"已创建|创建成功|已发布|发布成功|已保存|评论成功)", re.I)


def product(url):
    p = urlsplit(url)
    if p.scheme != "https" or p.username is not None:
        return ""
    if is_confluence(url) or re.search(r"/(?:wiki|confluence)(?:/|$)|/pages/(?:editpage|createpage)\.action", p.path, re.I):
        return "confluence"
    if jira_key(url) or re.search(r"/(?:jira|secure|projects)(?:/|$)", p.path, re.I):
        return "jira"
    prefix = (p.hostname or "").split(".")[0].lower()
    if prefix in {"wiki", "confluence", "jira"}:
        return "jira" if prefix == "jira" else "confluence"
    return ""


def portal(url):
    p = urlsplit(url)
    return bool(product(url) and re.fullmatch(
        r"/(?:(?:jira|wiki|confluence)/?)?(?:(?:search|home|projects|dashboard|your-work|issues|spaces)(?:/[\w.-]+)*"
        r"|(?:software|servicedesk)/projects(?:/[\w.-]+)*|secure/(?:Dashboard|CreateIssue!default|CreateIssue|RapidBoard)\.jspa|"
        r"pages/(?:createpage|editpage)\.action|dosearchsite\.action|spaces/[\w.-]+/pages/edit(?:-v2)?/\d+)?/?",
        p.path, re.I))


def classify(kind, role, name, expanded, inside, application):
    """Treat ambiguous buttons as inert. Authority comes from the task and the approval, never a page label."""
    if PROTECTED.search(name):
        return []
    label = name.strip()
    if role in {"searchbox", "textbox", "combobox"} or kind in (50003, 50004):
        if role == "searchbox" or re.match(r"^(?:quick )?(?:search|find|搜索|查找)", label, re.I):
            return ["search"]
        if re.match(r"^(?:project|issue type|work type|priority|component|space|parent|项目|类型|优先级|空间)", label, re.I):
            return ["select"]
        if re.match(r"^(?:summary|title|description|comment|content|body|page title|page content|editor|rich text|"
                    r"add a comment|write a comment|what needs to be done|摘要|标题|描述|正文|内容|评论|编辑器)", label, re.I):
            return ["append"] if (re.search(r"body|page content|editor|正文|编辑器", label, re.I)
                                  or application == "confluence" and re.match(r"content|rich text|内容", label, re.I)) else ["fill"]
        return []
    if role in {"option", "listitem"} and kind == 50007 and label:
        return ["select"]
    if role == "tab" or kind == 50019:
        return ["tab"] if label else []
    if kind == 50006 or role in {"img", "graphics-document"}:
        return ["hover", "reveal", "locate", "point", "drag"] if inside else []
    if kind not in (50000, 50005, 50011, 50031) and role not in {"button", "link", "menuitem", "summary"}:
        return []
    if re.fullmatch(r"(?:quick )?search(?: confluence| jira)?|搜索|查找", label, re.I):
        return ["open_search"]
    if re.fullmatch(r"(?:page |version |view )?history|page versions|版本历史|页面历史|历史记录", label, re.I):
        return ["history"]
    if inside and (expanded == 0 or re.fullmatch(r"expand(?: all| section)?|show (?:more|details)|展开(?:全部)?|显示更多", label, re.I)):
        return ["expand"]
    if re.fullmatch(r"zoom (?:in|out)|fit (?:to )?(?:width|screen|page)|放大|缩小|适应宽度", label, re.I):
        return ["zoom"]
    if application and re.fullmatch(r"create(?: issue| work item| page)?|new (?:issue|page)|edit(?: page)?|"
                                    r"add (?:a )?comment|comment|创建(?:工单|页面)?|编辑(?:页面)?|添加评论|评论", label, re.I):
        return ["begin", "submit"] if re.fullmatch(r"create(?: issue| work item| page)?|comment|创建(?:工单|页面)?|评论", label, re.I) else ["begin"]
    if application and re.fullmatch(r"publish(?: changes| page)?|update|save(?: changes)?|post(?: comment)?|"
                                    r"submit|发布(?:页面)?|更新|保存|提交|发表评论", label, re.I):
        return ["submit"]
    if inside and kind == 50005:
        return ["hover", "reveal"]
    return []
