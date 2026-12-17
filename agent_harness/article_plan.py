"""Viewport planning shared by the in-process, worker and isolated Windows readers."""
from hashlib import sha256
import math
import re


def keywords(question):
    question = re.sub(r"https?://\S+", " ", question.casefold())
    ignored = set("the and with from into this current these those read find article confluence page diagram screenshot "
                  "about flowchart please what explain display show deep entire summarize full vision image linked".split())
    words = [s for s in re.findall(r"[a-z0-9_-]{3,}|[\u3400-\u9fff]+", question) if s not in ignored]
    tokens = []
    for word in words:
        if "\u3400" <= word[0] <= "\u9fff":
            tokens.extend(word[n:n+2] for n in range(len(word)-1) if word[n:n+2] not in {
                "请看", "请读", "这个", "文章", "内容", "页面", "阅读", "截图", "图片", "深度", "流程", "程图"})
        else:
            tokens.append(word[:40])
    return list(dict.fromkeys(tokens))[:24]


def starts(length, size, overlap):
    if length <= size:
        return [0]
    step = max(1, math.floor(size * (1 - overlap / 100)))
    count = math.ceil((length - size) / step)
    return [min(i * step, length - size) for i in range(min(4096, count + 1))]


def ranked(rects, anchors, mode):
    """An anchor is an (x, y, weight) point relative to the article, in CSS or device pixels."""
    if mode != "adaptive" or not anchors:
        return list(enumerate(rects))
    def score(item):
        n, (left, top, w, h) = item
        weight = sum(p for x, y, p in anchors[:1000] if left <= x < left + w and top <= y < top + h)
        return -weight, n
    return sorted(enumerate(rects), key=score)


def window(rects, anchors, options):
    mode = options.get("mode", "deep")
    ordered = ranked(rects, anchors, mode)
    signature = sha256(str((rects, [i for i, _ in ordered])).encode()).hexdigest()[:20]
    offset = options.get("offset", 0)
    if (options.get("signature") not in (None, signature) or not 0 <= offset < len(ordered)
            or len(rects) >= 4096):
        raise ValueError("The article layout changed or the article is too large.")
    count = min(6, max(1, options.get("batch_size", 6)))
    return ordered[offset:offset + count], {"signature": signature, "offset": offset,
                                           "total": len(ordered), "regions": [], "scanned": 0}
