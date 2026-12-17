"""In-memory PNG clips of one authorized, rendered Playwright article."""
import base64
from contextlib import suppress

from .browser_targets import confluence_landing, is_confluence, is_short_link, page_parts, space_home
from .errors import HarnessError
from .article_plan import starts, window


_MAX_TILES = 6
_MAX_PNG = 2 * 1024 * 1024
_MAX_TOTAL = 8 * 1024 * 1024


# Hold the original document by reference. Never use a locator which can silently
# resolve to the same selector on a different document after a navigation.
_PREPARE = r"""state => {
    const refuse = reason => ({gaps: [reason]});
    const visible = el => el.getClientRects().length && el.checkVisibility({
        opacityProperty: true, visibilityProperty: true
    });
    const any = selector => [...document.querySelectorAll(selector)].some(visible);
    const login = /^(?:sign in\b|log in\b|verify your identity\b|access denied\b|forbidden\b|page not found\b|登录|身份验证|无权访问)/i;
    if (document !== state.doc || location.href !== state.url || document.designMode === 'on' ||
        document.fullscreenElement || any('dialog,[role=dialog],[role=alertdialog],[aria-modal=true],[popover],input[type=password]') ||
        login.test(document.title.trim()) || [...document.querySelectorAll('h1,[role=heading],[role=alert]')]
            .some(el => visible(el) && login.test(el.innerText.trim()))) {
        return refuse('A sign-in, modal or protected page prevented visual reading.');
    }
    const excluded = 'nav,aside,footer,header,form,input,select,textarea,button,iframe,object,embed,video,' +
        '[contenteditable]:not([contenteditable=false]),[role=textbox],[role=searchbox],[role=combobox],' +
        '[role=button],[role=menu],[role=toolbar],[role=banner],[role=contentinfo],[role=navigation],' +
        '[role=complementary],[role=tree],[role=search],[role=form],[hidden],[aria-hidden=true],' +
        '#sidebar,.sidebar,.aui-sidebar,[data-testid*="sidebar" i],#comments-section,[data-testid="comments-section"]';
    let root;
    for (const selector of ['#main-content,[data-testid="page-content"]', '.wiki-content', 'article', 'main,[role=main]']) {
        const found = [...document.querySelectorAll(selector)].filter(el => visible(el) && !el.closest(excluded));
        if (found.length > 1) break;
        if (found.length) { root = found[0]; break; }
    }
    if (!root || root === document.body || root === document.documentElement ||
        root.closest('[aria-busy=true]') || root.querySelector('[aria-busy=true]') ||
        ![...root.querySelectorAll('p,li,pre,blockquote,img,svg,canvas,table,[role=table],[role=img]')]
            .some(el => visible(el) && !el.closest(excluded))) {
        return refuse('A single, loaded article boundary could not be verified.');
    }
    const elements = document.querySelectorAll('*');
    if (elements.length > 25000) return refuse('The article was too complex to mask safely.');
    const gaps = new Set();
    if ([...root.querySelectorAll(excluded)].some(visible))
        gaps.add('Controls, embedded frames or other non-article regions were masked.');
    if (root.querySelector('details:not([open]),[aria-expanded=false]'))
        gaps.add('Collapsed content was not opened.');
    if ([...root.querySelectorAll('img')].some(el => !el.complete || !el.naturalWidth))
        gaps.add('Some images had not loaded.');
    const box = () => {
        let {left, top, right, bottom} = root.getBoundingClientRect();
        for (let el = root.parentElement; el && el !== document.body; el = el.parentElement) {
            const style = getComputedStyle(el), rect = el.getBoundingClientRect();
            if (style.overflowX !== 'visible') {
                left = Math.max(left, rect.left + el.clientLeft);
                right = Math.min(right, rect.left + el.clientLeft + el.clientWidth);
            }
            if (style.overflowY !== 'visible') {
                top = Math.max(top, rect.top + el.clientTop);
                bottom = Math.min(bottom, rect.top + el.clientTop + el.clientHeight);
            }
        }
        const x = Math.max(0, Math.ceil(left + scrollX)), y = Math.max(0, Math.ceil(top + scrollY));
        const width = Math.min(document.documentElement.scrollWidth, Math.floor(right + scrollX)) - x;
        const height = Math.min(document.documentElement.scrollHeight, Math.floor(bottom + scrollY)) - y;
        return {x, y, width, height};
    };
    const rect = box();
    if (rect.width < 16 || rect.height < 16) return refuse('The article was outside the rendered area.');
    if (rect.width + 2 < root.offsetWidth || rect.height + 2 < root.offsetHeight)
        gaps.add('A nested scrolling area clipped the article.');
    for (const el of [root, ...root.querySelectorAll('*')]) {
        if (!visible(el) || el.closest(excluded)) continue;
        const style = getComputedStyle(el);
        if (el.shadowRoot || style.position === 'fixed')
            return refuse('A floating or encapsulated region could not be isolated safely.');
        if ((style.overflowY !== 'visible' && el.scrollHeight > el.clientHeight + 2) ||
            (style.overflowX !== 'visible' && el.scrollWidth > el.clientWidth + 2))
            gaps.add('A nested scrolling area clipped the article.');
    }
    // An adopted stylesheet leaves the original nodes, styles and scroll offsets intact.
    let path = '';
    for (let el = root; el.parentElement; el = el.parentElement)
        path = ' > :nth-child(' + ([...el.parentElement.children].indexOf(el) + 1) + ')' + path;
    path = ':root' + path;
    const outside = ':not(:is(' + path + ',' + path + ' *))';
    const blocked = ':is(' + excluded + ')';
    const sheet = state.sheet = new CSSStyleSheet();
    sheet.replaceSync(outside + ',' + outside + '::before,' + outside + '::after,' + blocked + ',' + blocked +
        ' * {visibility:hidden!important;transition:none!important}' +
        blocked + '{opacity:0!important}' + path + '{visibility:visible!important}');
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    const safe = () => visible(root) && document.adoptedStyleSheets.includes(sheet) &&
        [...elements].every(el => (root.contains(el) && !el.closest(excluded)) ||
            getComputedStyle(el).visibility !== 'visible');
    if (!safe()) return refuse('The browser could not mask non-article content.');
    let changed = false;
    state.observer = new MutationObserver(() => { changed = true; });
    state.observer.observe(document, {childList: true, subtree: true, attributes: true, characterData: true});
    state.valid = () => !changed && document === state.doc && location.href === state.url &&
        root.isConnected && JSON.stringify(box()) === JSON.stringify(rect) && safe();
    const anchors = [];
    for (const el of root.querySelectorAll('h1,h2,h3,h4,h5,h6,[role=heading],p,img,canvas,svg,[role=img],tr')) {
        if (anchors.length >= 1000 || !visible(el) || el.closest(excluded)) continue;
        const label = (el.innerText || el.getAttribute("alt") || el.getAttribute("aria-label") || "").toLowerCase();
        const weight = (el.matches('img,canvas,svg,[role=img]') ? 2 : 0) +
            state.terms.filter(word => label.includes(word)).length * (el.matches('p,tr') ? 5 : 20);
        const b = el.getBoundingClientRect();
        if (weight) anchors.push([b.left + b.width/2 + scrollX - rect.x, b.top + b.height/2 + scrollY - rect.y, weight]);
    }
    return {rect, anchors, gaps: [...gaps]};
}"""

_RESTORE = """state => {
    state.observer?.disconnect();
    if (state.sheet)
        state.doc.adoptedStyleSheets = state.doc.adoptedStyleSheets.filter(sheet => sheet !== state.sheet);
}"""


def _clips(x, y, width, height):
    for top in range(y, y + height, 1100):
        for left in range(x, x + width, 1440):
            yield {"x": left, "y": top, "width": min(1440, x + width - left),
                   "height": min(1100, y + height - top)}


def _halves(clip):
    # Dense diagrams can exceed the PNG limit. Split, preserving the original pixels.
    axis, size = ("x", "width") if clip["width"] > 2 * clip["height"] else ("y", "height")
    half = clip[size] // 2
    yield {**clip, size: half}
    yield {**clip, axis: clip[axis] + half, size: clip[size] - half}


async def capture_article(browser, options=None):
    """Called with browser.operation held after approval. Never return pixels on a scope change."""
    page = browser.page
    entry, landing, navigation = browser.entry_url, browser.entry_landing_url, browser.navigation
    address = page.url if page else ""
    blocked = HarnessError("computer_use_blocked", "The approved Confluence article could not be verified for capture.",
                           "browser")

    async def verify():
        if (not page or browser.page is not page or page.url != address or browser.navigation != navigation
                or browser.entry_url != entry or browser.entry_landing_url != landing or browser.entry_error
                or landing != address or page_parts(entry).scheme != "https" or not browser.same_origin(address)
                or not is_confluence(entry) or space_home(address) or is_short_link(address)
                or not confluence_landing(entry, address) or not browser.operation.locked()):
            raise blocked
        await browser.require_control()

    async def capture_clip(clip):
        nonlocal total
        if len(tiles) >= _MAX_TILES:
            gaps.append("The article exceeded the six-image limit.")
            return False
        await verify()
        if not await state.evaluate("state => state.valid()"):
            raise blocked
        # full_page selects document coordinates. A clip is mandatory on every call.
        png = await page.screenshot(type="png", full_page=True, clip=clip, scale="css",
                                    caret="initial", timeout=5000)
        if not await state.evaluate("state => state.valid()"):
            raise blocked
        if len(png) > _MAX_PNG and clip["width"] * clip["height"] > 450_000:
            for part in _halves(clip):
                if not await capture_clip(part):
                    return False
            return True
        if len(png) > _MAX_PNG or total + len(png) > _MAX_TOTAL:
            gaps.append("The visual read stopped at the image byte limit.")
            return False
        total += len(png)
        tiles.append(base64.b64encode(png).decode("ascii"))
        return True

    tiles, total = [], 0
    state = progress = None
    try:
        await verify()
        state = await page.evaluate_handle("terms => ({doc: document, url: location.href, terms})",
                                           (options or {}).get("terms", []))
        await verify()
        try:
            plan = await state.evaluate(_PREPARE)
            gaps = plan["gaps"]
            rect = plan.get("rect")
            if rect and options:
                w, h = min(rect["width"], 950), min(rect["height"], 540)
                xs = starts(rect["width"], w, options["overlap"])
                ys = starts(rect["height"], h, options["overlap"])
                if len(xs) * len(ys) >= 4096:
                    raise blocked
                rects = [(x, y, w, h) for y in ys for x in xs]
                batch, progress = window(rects, plan["anchors"], options)
                for region, (x, y, width, height) in batch:
                    if not await capture_clip(dict(x=rect["x"]+x, y=rect["y"]+y, width=width, height=height)):
                        break
                    progress["regions"].append(region)
                    progress["scanned"] += 1
            elif rect:
                for clip in _clips(**rect):
                    if not await capture_clip(clip):
                        break
        finally:
            await state.evaluate(_RESTORE)
        await verify()
        if not await state.evaluate("state => state.doc === document && state.url === location.href"):
            raise blocked
        return {"vision_tiles": tiles, "vision_gaps": gaps, **({"vision_progress": progress} if progress else {})}
    except HarnessError:
        raise
    except Exception:
        raise blocked from None
    finally:
        if state:
            with suppress(Exception):
                await state.dispose()
