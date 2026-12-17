"""The isolated UI Automation process re-resolves every reference before use."""
from base64 import b64encode
import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
from hashlib import sha256
import json
import re
import time
from urllib.parse import urlsplit

if __package__:
    from .edge_controls import classify, product, PROTECTED, POINTER
    from .edge_native_input import pointer, type_text
    from .edge_vision_capture import _png, intersection
else:
    from edge_controls import classify, product, PROTECTED, POINTER
    from edge_native_input import pointer, type_text
    from edge_vision_capture import _png, intersection


def digest(obj):
    return sha256(json.dumps(obj, ensure_ascii=True, sort_keys=True).encode()).hexdigest()[:32]


def _apply(api, automation, hwnd, document, current, node, control, request):
    action, value = request["action"], request.get("value", "")
    if action not in control["actions"] or not current() or node.property(api._IS_PASSWORD) or not node.property(30010):
        raise OSError("Action not supported.")
    def pattern(number, iid, *args):
        with node.interface(api.Element.PATTERN, (c.c_int, api._POINTER), (number, api.guid(iid))) as p:
            if not p:
                raise OSError("Control does not implement this operation.")
            if not current():
                raise OSError("Page changed.")
            api.check(p.method(3, api._HRESULT, *([c.c_wchar_p] if args else []))(p.ptr, *args))

    if action == "reveal":
        pattern(10017, "B488300F-D015-4F19-9C29-BB595E3645EF")
    elif action in POINTER | {"locate"}:
        bounds = api._bounds(node)
        if list(bounds) != control["rect"] or intersection(bounds, api._bounds(document)) != bounds:
            raise OSError("Control must be completely visible.")
        if action == "locate":
            if not api._allowed():
                raise OSError("Capture is disabled.")
            with ExitStack() as stack:
                article, excluded, _, _, _ = api._layout(automation, document, stack)
                if (intersection(api._bounds(article), bounds) != bounds
                        or any(intersection(bounds, x) for x in excluded)):
                    raise OSError("Could not isolate the diagram.")
            data = _png(bounds[2]-bounds[0], bounds[3]-bounds[1], api._capture(hwnd, bounds))
            if not data or len(data) > 2 * 1024**2 or not current() or api._bounds(node) != bounds:
                raise OSError("Image was not safely available.")
            return {"image": b64encode(data).decode(), "pixels": digest(b64encode(data).decode())}
        if request.get("pixels"):
            pixels = _apply(api, automation, hwnd, document, current, node, control, {"action":"locate"})
            if pixels["pixels"] != request["pixels"]:
                raise OSError("Image changed.")
        def at(x, y):
            return (bounds[0]+int((bounds[2]-bounds[0])*x/1000), bounds[1]+int((bounds[3]-bounds[1])*y/1000))
        pointer(api, automation, hwnd, node, current, action, at(request.get("x",500),request.get("y",500)),
                at(request["to_x"], request["to_y"]) if action == "drag" else None)
    elif action == "append":
        original = node.property(api._VALUE) or ""
        type_text(api, hwnd, node, current, value, append=True)
        for _ in range(12):
            if not current():
                raise OSError("The approved page changed while editing.")
            observed = (node.property(api._VALUE) or "").replace("\r\n", "\n")
            if observed.endswith(value) and observed.startswith(original.replace("\r\n", "\n").rstrip("\n")):
                break
            time.sleep(.12)
        else:
            raise OSError("The appended text could not be verified.")
    elif action in {"fill", "search"} or (action == "select" and control["kind"] in (50003, 50004)):
        pattern(10002, "A94CD8B1-0844-4CD6-9D2D-640537AB39E9", value)
        # Edge updates its accessibility value asynchronously after SetValue.
        for _ in range(10):
            if not current():
                raise OSError("The approved page changed while editing.")
            if node.property(api._VALUE) == value:
                break
            time.sleep(.1)
        else:
            raise OSError("The field did not retain the intended text.")
        if action == "search":
            type_text(api, hwnd, node, current, "", enter=True)
    elif action == "expand" and node.property(30028):
        pattern(10005, "619be086-1f4e-4ee4-bafa-210128738730")
    elif action in {"tab", "select"} and node.property(30036):
        pattern(10010, "a8efa66a-0fda-421a-9194-38021f3578ea")
    else:
        pattern(10000, "fb377fbe-8ea6-46d5-9c73-6499642d3059")
    return {"dispatched": True}


def interact(api, automation, document, hwnd, address, current, request):
    """Read only approved controls and small, visible result excerpts. Never expose field values to the model."""
    controls, text, links, inputs, notices = [], [], [], [], []
    selected = None
    count = 0
    title = document.text(api.Element.NAME)
    app = product(address)
    window = api._bounds(document)
    if not app or not current() or api._LOGIN.match(title) or re.search(
            r"/(?:login|signin|sso|oauth|auth|mfa|account|security)(?:/|$)", urlsplit(address).path, re.I):
        return {"blocked": "Sign in manually, then return to the approved article or ticket."}

    def walk(parent, path, inside=False, in_notice=False):
        nonlocal selected, count
        for n, node in enumerate(api.cached_children(parent)):
            count += 1
            if count > 25000 or len(path) > 90:
                raise OSError("Control tree too large.")
            get = lambda key: node.property(key, cached=True)
            role = get(api._ARIA_ROLE) or ""
            kind = get(api._CONTROL_TYPE)
            if kind == api._DOCUMENT:
                continue
            if get(api._IS_PASSWORD):
                raise OSError("Authentication field.")
            main = inside or role in {"main", "article"}
            status = in_notice or role in {"alert","status"}
            name = " ".join((get(api._NAME) or "").split())
            if role in {"alert", "status", "heading"} and (api._LOGIN.match(name) or api.SIGN_IN_FAILURE.match(name)):
                raise OSError("Sign-in required.")
            bounds = api._bounds(node, True)
            if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                if role not in {"textbox", "combobox", "searchbox"}:
                    walk(node, [*path,n], main, status)
                continue
            visible = bool(intersection(window,bounds) and not get(api._OFFSCREEN))
            if status and visible and name and not PROTECTED.search(name):
                notices.append(name[:300])
            if kind == api._LINK and name and not PROTECTED.search(name) and len(links) < 80:
                link = node.property(api._VALUE) or ""
                target = urlsplit(link)
                if (target.scheme == "https" and target.netloc == urlsplit(address).netloc and not target.username
                        and product(link) and not re.search(r"/(?:logout|delete|remove|download|attachments|admin)", target.path, re.I)):
                    links.append({"title":name[:160], "url":link})
            if len(text) < 120 and visible and (kind == api._TEXT or role == "heading") and name and not PROTECTED.search(name):
                text.append(name[:240])
            actions = classify(kind, role, name, get(api._EXPAND_STATE), main, app)
            if actions and not visible:
                actions = ["reveal"] if any(a in actions for a in ("reveal","expand","tab","fill","append")) else []
            if actions and len(controls) < 120:
                ref = [*path, n]
                record = {"role":role or "control", "kind":kind, "label":name[:200], "actions":actions,
                          "visible":visible, "rect":list(bounds), "id":len(controls)+1, "inside":main}
                if not visible and "expand" in classify(kind, role, name, get(api._EXPAND_STATE), main, app):
                    record["collapsed"] = True
                record["key"] = digest((ref, record, name, get(api._EXPAND_STATE)))
                controls.append(record)
                if request.get("key") == record["key"]:
                    node.method(1, w.ULONG)(node.ptr)
                    selected = stack.enter_context(api.Interface(node.ptr)), record
            if role in {"textbox","searchbox","combobox"} or kind in (api._EDIT, api._COMBO):
                if visible:
                    inputs.append(digest((name, node.property(api._VALUE) or "")))
                continue
            walk(node, [*path,n], main, status)

    with ExitStack() as stack:
        with api.cached_tree(automation, document, geometry=True) as root:
            walk(root, [])
        if not current():
            return {"blocked": "The Edge document changed."}
        _, scroll = api._scroll_owner(automation, document, document, stack)
        if scroll:
            position = round(scroll.get(6, c.c_double).value, 2)
            page_scroll = {"role":"document", "label":"Page scroll", "actions":["scroll"], "id":len(controls)+1,
                           "visible":True, "key":digest((address,title,window,position))}
            controls.append(page_scroll)
        fingerprint = digest([address,title,controls,inputs,text,notices])
        if request["action"] == "inspect":
            return {"controls":controls, "panel_revision":fingerprint, "notices":notices[:6], "panel_title":title[:200],
                    "excerpt":"\n".join(text)[:4500], "links":links, "truncated":len(controls)>=120}
        if (scroll and request["action"] == "scroll" and request.get("key") == page_scroll["key"]
                and request.get("revision") == fingerprint and request.get("value") in ("up","down") and current()):
            direction = 3 if request["value"] == "down" else 0
            api.check(scroll.method(3, api._HRESULT, c.c_int, c.c_int)(scroll.ptr, 2, direction))
            return {"dispatched":True}
        if not selected or request.get("revision") != fingerprint:
            return {"blocked":"The page or control changed after observation. Inspect the page again."}
        return _apply(api, automation, hwnd, document, current, *selected, request)
