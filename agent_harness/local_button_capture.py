"""The managed browser can visually disambiguate existing local click handles only."""
from base64 import b64encode
from hashlib import sha256
import re
import sys

from .edge_button_capture import hide_control
from .errors import HarnessError
from .operational_browser import _blocked


def eligible(control):
    return (control.get("role") in {"button","tab","menuitem"} and "click" in control.get("actions", ())
            and not hide_control(50000,control["role"],control["label"])
            and not re.search(r"\b(?:submit|publish|save|edit|create|buy|pay|approve|send|apply|confirm)\b|"
                              r"提交|保存|编辑|发布|审批|付款|确认|创建",control["label"],re.I))


async def _frame(browser, observation):
    if sys.platform == "win32":
        from .edge_image_ocr import _allowed
        if not _allowed():
            raise _blocked("Screenshots are disabled.")
    page = browser.page
    await browser.require_control()
    if (not browser.local or not page or page is not browser._owned_page or not browser.latest
            or browser.latest["id"] != observation or not browser.same_origin(page.url)):
        raise _blocked("This local view is no longer available.")
    if not await page.evaluate("() => document.visibilityState === 'visible'"):
        raise _blocked("Select the approved local tab.")
    if await page.locator("iframe:visible,frame:visible,dialog:visible,[role=dialog]:visible").count():
        raise _blocked("The local page contains a dialog or embedded document.")
    size = await page.evaluate("() => [innerWidth,innerHeight]")
    width,height = size
    if not (16 <= width <= 4096 and 16 <= height <= 4096 and width*height <= 4_000_000):
        raise _blocked("The local viewport is outside the capture limits.")
    start = browser.navigation, page.url
    masks = [page.locator("input,textarea,select,[contenteditable],[role=textbox],[role=combobox],[role=searchbox],"
                          "[autocomplete],[data-sensitive],iframe,frame")]
    boxes = []
    for control in browser.latest["controls"]:
        ref = control["ref"]
        node = browser.handles[ref][0]
        if not eligible(control):
            continue
        rect = await node.evaluate("""node => {
            if (node.closest('a,form,[contenteditable],[data-sensitive]') || node.matches('[disabled],[aria-disabled=true]') ||
                node.querySelector('input,textarea,select,[contenteditable],a')) return null;
            const b = node.getBoundingClientRect();
            const hit = document.elementFromPoint(b.x + b.width/2, b.y + b.height/2);
            return hit && node.contains(hit) ? [b.left,b.top,b.right,b.bottom].map(Math.round) : null;
        }""")
        if rect:
            l,t,r,b = rect
            if 0 <= l < r <= width and 0 <= t < b <= height and 10 <= r-l <= 520 and 10 <= b-t <= 168:
                boxes.append(dict(key=ref, rect=rect))
    image = await page.screenshot(type="png", scale="css", mask=masks, mask_color="#585858", timeout=6000)
    await browser.require_control()
    if (start != (browser.navigation, page.url) or page is not browser.page or not browser.latest
            or browser.latest["id"] != observation or len(image) > 2*1024*1024
            or not await page.evaluate("() => document.visibilityState === 'visible'")):
        raise _blocked("The local view changed or exceeded the image limit.")
    return dict(image=b64encode(image).decode("ascii"),width=width,height=height,pixels=sha256(image).hexdigest(),
                candidates=boxes,tab=str(id(page)),document=str(browser.navigation))


async def local_button(browser, observation, selection=None):
    dispatched = False
    async with browser.operation:
        try:
            frame = await _frame(browser, observation)
            if selection is None:
                return frame
            ref, proof = selection["key"], selection["visual"]
            if (any(proof[k] != frame[k] for k in ("pixels","tab","document"))
                    or dict(key=ref,rect=proof["rect"]) not in frame["candidates"]):
                raise _blocked("The proposed local button changed. No click was sent.")
            node,_ = await browser.approved_control(observation,ref,"click")
            await browser.require_control()
            dispatched = True
            await node.click(timeout=3000)
            return {"dispatched":True}
        except HarnessError:
            raise
        except Exception:
            if dispatched:
                raise HarnessError("computer_outcome_unknown","Inspect the local page. Do not repeat the click.","browser") from None
            raise _blocked("The approved local control is unavailable.") from None
