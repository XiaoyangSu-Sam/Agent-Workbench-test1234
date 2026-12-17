"""Resolve the operator's reading preferences for this turn, including attached-page continuation."""
import re
from .read_recovery import _declines_vision
from ..article_plan import keywords
from ..config import BrowserPreferences


class ArticleTask:
    def __init__(self, execution, wording, request):
        self.question = wording.split("\n\n[Workspace context]\n", 1)[0]
        self.options = getattr(execution, "browser_use", BrowserPreferences()).model_copy()
        self.resume = bool(re.search(r"\b(?:resume|continue) (?:the )?(?:visual |deep |article )?read|继续(?:看图|深读|阅读|读|扫描)",
                                     self.question, re.I))
        if re.search(r"\bdeep read(?:ing)?\b|深读|深度阅读|完整扫描", self.question, re.I):
            self.options.reading = "deep"
        if re.search(r"\bquick read\b|快速阅读", self.question, re.I):
            self.options.reading = "quick"
        if self.options.reading == "quick" or _declines_vision(self.question):
            self.options.vision = False
        if request and request.linked_read and request.linked_read.get("investigate"):
            request.linked_read.update(max_depth=self.options.depth, max_pages=self.options.related_pages)
        self.start = None

    def prepare(self, result, request, browser):
        if not request or request.kind != "browser Confluence page" or not browser:
            return
        page = result.get("confluence_page") or {}
        outline = page.get("outline") or {}
        gaps = " ".join(page.get("gaps", result.get("gaps", ())))
        if self.options.vision and (self.options.reading == "deep" or
                (outline.get("image_labels") or re.search(r"Text extraction (?:omitted images|included only)", gaps))):
            request.wants_vision = True
        if outline:
            terms = keywords(self.question)
            ranked = sorted(outline["headings"], key=lambda h: -sum(t in h["title"].casefold() for t in terms))
            outline["priority"] = [h["title"] for h in ranked[:6] if any(t in h["title"].casefold() for t in terms)]
            outline["mode"] = self.options.reading
        saved = getattr(browser, "text_checkpoint", None)
        if (self.resume and saved and saved["url"] == result.get("url") and saved["revision"]
                and saved["revision"] == page.get("revision") and page.get("next_cursor")):
            self.start = saved
            result["previous_read"] = {"characters": saved["cursor"], "last_excerpt": saved["excerpt"]}
        if self.resume and not getattr(browser, "vision_checkpoint", None) and self.start:
            request.wants_vision = False

    def record(self, browser, request, result):
        if not browser or not request or request.kind != "browser Confluence page":
            return
        page = result.get("confluence_page") or {}
        if not request.browser_source or not page:
            return
        if self.start and request.next_cursor:
            request.next_cursor = self.start["cursor"]
            request.browser_source["gaps"].append("Resumed at character %d. Earlier evidence is in the previous turn."
                                                   % request.next_cursor)
            self.start = None
        browser.text_checkpoint = None
        if request.next_cursor:
            browser.text_checkpoint = {"url": result.get("url"), "revision": page.get("revision"),
                                       "cursor": request.next_cursor, "excerpt": page["text"][-900:]}
