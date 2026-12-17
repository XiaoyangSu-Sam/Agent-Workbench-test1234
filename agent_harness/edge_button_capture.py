"""Visible work-page buttons. Only this isolated helper handles screen positions and native input."""
from base64 import b64encode
from hashlib import sha256
import re

if __package__:
    from .edge_controls import PROTECTED
    from .edge_native_input import pointer
    from .edge_vision_capture import CaptureBlocked, MAX_TILE_BYTES, _png, intersection
else:
    from edge_controls import PROTECTED
    from edge_native_input import pointer
    from edge_vision_capture import CaptureBlocked, MAX_TILE_BYTES, _png, intersection


HIDE = re.compile(r"\b(?:account|profile|avatar|identity|billing|private key|api key|session id|sign out|"
                  r"download|publish all|admin|manage access|reset|unsubscribe|discard|approve|grant|revoke|"
                  r"install|subscribe|buy|purchase|pay|authorize)\b|账户|账号|个人资料|下载|重置|审批|授权|付款", re.I)


def hide_control(kind, role, name):
    return (kind in {50003, 50004, 50030} or role in {"textbox", "combobox", "searchbox", "iframe", "document"}
            or bool(PROTECTED.search(name) or HIDE.search(name)))


def button_candidate(kind, role, box, viewport, actions, enabled, focusable, invoke):
    """Use unnamed buttons and custom clickable surfaces, never fields, links or whole documents."""
    if (not enabled or role in {"link", "checkbox", "switch", "radio", "slider", "option", "heading"}
            or kind in {50003, 50004, 50005, 50030} or intersection(box, viewport) != box
            or not (10 <= box[2]-box[0] <= 520 and 10 <= box[3]-box[1] <= 168)):
        return False
    if actions and not set(actions).issubset({"hover", "point", "reveal", "drag", "locate"}):
        return False
    return bool(kind in {50000, 50011} or role in {"button", "menuitem"}
                or (kind == 50006 and box[2]-box[0] <= 144 and box[3]-box[1] <= 96)
                or (kind in {50006, 50020, 50025, 50026, 50033} and (focusable or invoke)))


def masked_pixels(data, area, exclusions):
    """Mask entire protected rectangles plus a small rounding margin in a top-down BGRA buffer."""
    x, y, right, bottom = area
    stride = (right-x)*4
    if not data or len(data) != stride*(bottom-y) or len(exclusions) > 1024:
        raise OSError("The visible page could not be isolated.")
    out = bytearray(data)
    for left, top, end, last in exclusions:
        cut = intersection(area, (left-2, top-2, end+2, last+2))
        if not cut:
            continue
        l, t, r, b = cut
        mask = b"\x58\x58\x58\xff" * (r-l)
        for row in range(t-y, b-y):
            start = row*stride + (l-x)*4
            out[start:start+len(mask)] = mask
    return out


def viewport_image(api, document, hwnd, current, request, area, masks, candidates):
    if not current() or area != api._bounds(document) or not api._allowed():
        raise OSError("Page capture is unavailable.")
    x, y, right, bottom = area
    width, height = right-x, bottom-y
    pixels = masked_pixels(api._capture(hwnd, area, request["_pid"]), area, masks)
    if not current() or api._bounds(document) != area or not api._allowed():
        raise OSError("Page changed during capture.")
    try:
        png = _png(width, height, pixels)
    except CaptureBlocked:
        raise OSError("No usable image.") from None
    if not png or len(png) > MAX_TILE_BYTES:
        raise OSError("Unsupported size or unavailable capture.")
    targets = []
    for key, bounds in candidates:
        if any(intersection(bounds, m) for m in masks):
            continue
        l, t, r, b = bounds
        targets.append(dict(key=key, bounds=list(bounds), rect=[l-x, t-y, r-x, b-y]))
    return dict(image=b64encode(png).decode("ascii"), width=width, height=height,
                candidates=targets, pixels=sha256(png).hexdigest(), document=api._identity(document),
                tab=request["_tab"])


def click_button(api, automation, hwnd, current, node, request, capture):
    # A model can choose a numbered rectangle. It cannot supply a click coordinate.
    proof = request["visual"]
    if not node or any(proof.get(k) != capture[k] for k in ("pixels", "document", "tab")):
        raise OSError("The selected tab or visible page changed.")
    candidate = next((c for c in capture["candidates"] if c["key"] == request["key"]), None)
    if (not candidate or candidate["rect"] != proof.get("rect") or not node.property(30010)
            or node.property(api._IS_PASSWORD) or node.property(api._OFFSCREEN)):
        raise OSError("Button is no longer eligible.")
    l, t, r, b = api._bounds(node)
    if [l,t,r,b] != candidate["bounds"] or not current():
        raise OSError("Button moved.")
    pointer(api, automation, hwnd, node, current, "point", ((l+r)//2, (t+b)//2))
    return {"dispatched":True}
