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
    from .browser_semantics import NAVIGATION, TITLE, match_field, zone
    from .edge_button_capture import button_candidate, click_button, hide_control, viewport_image
    from .edge_controls import article_container, classify, product, PROTECTED, POINTER, SEARCH
    from .edge_native_input import pointer, type_text
    from .edge_vision_capture import _png, intersection
else:
    from browser_semantics import NAVIGATION, TITLE, match_field, zone
    from edge_button_capture import button_candidate, click_button, hide_control, viewport_image
    from edge_controls import article_container, classify, product, PROTECTED, POINTER, SEARCH
    from edge_native_input import pointer, type_text
    from edge_vision_capture import _png, intersection


def digest(obj):
    return sha256(json.dumps(obj, ensure_ascii=True, sort_keys=True).encode()).hexdigest()[:32]


def refused(reason):
    # Only use at a boundary with proof that no UI invocation could have happened.
    return {"blocked":reason, "input_sent":False}


def _apply(api, automation, hwnd, document, current, node, control, request):
    action, value = request["action"], request.get("value", "")
    if action not in control["actions"] or not current() or node.property(api._IS_PASSWORD) or not node.property(30010):
        return refused("The current control is unavailable. Inspect again.")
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
    elif action in {"fill", "search", "quick_search"} or (action == "select" and control["kind"] in (50003, 50004)):
        if "expected_title" in request and (node.property(api._VALUE) != request["expected_title"]
                or node.property(30046) is True or node.property(api._OFFSCREEN)):
            return refused("The original title or draft has changed. Check the editor.")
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
    elif action in {"expand", "menu", "open_search"} and node.property(30028):
        if node.property(api._EXPAND_STATE) != 0:
            raise OSError("This control is no longer collapsed.")
        pattern(10005, "619be086-1f4e-4ee4-bafa-210128738730")
    elif action in {"tab", "select"} and node.property(30036):
        pattern(10010, "a8efa66a-0fda-421a-9194-38021f3578ea")
    else:
        pattern(10000, "fb377fbe-8ea6-46d5-9c73-6499642d3059")
    return {"dispatched": True}


def interact(api, automation, document, hwnd, address, current, request):
    """Read only approved controls and small, visible result excerpts. Never expose field values to the model."""
    controls, text, links, inputs, notices = [], [], [], [], []
    candidates, masks = [], []
    visual = request["action"] == "visual_capture" or bool(request.get("visual"))
    chosen = None
    limited = False
    selected = None
    count = 0
    title = document.text(api.Element.NAME)
    app = "document" if request.get("_document") else product(address)
    anchor = request.get("field_anchor")
    matches, unknown_fields = [], []
    busy = False
    window = api._bounds(document)
    if not app or not current() or api._LOGIN.match(title) or re.search(
            r"/(?:login|signin|sso|oauth|auth|mfa|account|security)(?:/|$)", urlsplit(address).path, re.I):
        return {"blocked": "Sign in manually, then return to the approved article or ticket."}

    def walk(parent, path, inside=False, in_notice=False, in_control=False, navigation=False, editor=False):
        nonlocal selected, count, limited, chosen, busy
        for n, node in enumerate(api.cached_children(parent)):
            count += 1
            if count > 25000 or len(path) > 90:
                raise OSError("Control tree too large.")
            get = lambda key: node.property(key, cached=True)
            role = get(api._ARIA_ROLE) or ""
            kind = get(api._CONTROL_TYPE)
            if kind == api._BUTTON and get(30004) == "disclosure triangle":
                role = "summary"
            nested = in_control or kind in {api._BUTTON, api._LINK, 50011} or role in {"button", "link", "menuitem"}
            if kind == api._DOCUMENT:
                if not get(api._OFFSCREEN):
                    rect = api._bounds(node, True)
                    if visual and not intersection(window, rect):
                        raise OSError("An embedded document could not be masked.")
                    masks.append(rect)
                continue
            if get(api._IS_PASSWORD):
                raise OSError("Authentication field.")
            status = in_notice or role in {"alert","status"}
            name = " ".join((get(api._NAME) or "").split())
            main = inside or article_container(role, name, get(30011))
            nav = navigation or role in NAVIGATION
            form = editor or role in {"form","dialog","article","main"}
            aria = get(api._ARIA_PROPERTIES) or ""
            if not nav and not get(api._OFFSCREEN) and (role == "progressbar" or "busy=true" in aria):
                busy = True
            if not name and (kind in {api._BUTTON, api._LINK, 50011} or role in {"button", "menuitem"}):
                hint = " ".join((get(30013) or "").split())
                if hint and classify(kind, role, hint, None, False, app):
                    name = hint
            if role in {"alert", "status", "heading"} and (api._LOGIN.match(name) or api.SIGN_IN_FAILURE.match(name)):
                raise OSError("Sign-in required.")
            bounds = api._bounds(node, True)
            hidden = hide_control(kind, role, name + " " + (get(30013) or "") + " " + (get(30011) or ""))
            if hidden and intersection(window, bounds):
                masks.append(bounds)
            if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                if visual and hidden and not get(api._OFFSCREEN):
                    raise OSError("A protected control could not be masked.")
                if role not in {"textbox", "combobox", "searchbox"}:
                    walk(node, [*path,n], main, status, nested or hidden, nav, form)
                continue
            visible = bool(intersection(window,bounds) and not get(api._OFFSCREEN))
            if status and visible and name and not PROTECTED.search(name):
                notices.append(name[:300])
            if kind == api._LINK and name and not PROTECTED.search(name) and len(links) < 512:
                link = node.property(api._VALUE) or ""
                target = urlsplit(link)
                if (target.scheme == "https" and target.netloc == urlsplit(address).netloc and not target.username
                        and product(link) and not re.search(r"/(?:logout|delete|remove|download|attachments|admin)", target.path, re.I)):
                    links.append({"title":name[:160], "url":link})
            if len(text) < 120 and visible and (kind == api._TEXT or role == "heading") and name and not PROTECTED.search(name):
                text.append(name[:240])
            actions = classify(kind, role, name, get(api._EXPAND_STATE), main, app) if get(30010) is not False and not in_control else []
            # Global headers often contain the site's search and issue-creation buttons.
            # A page-tree item or navigation text can never become an editor.
            if nav:
                actions = [a for a in actions if a in SEARCH or (
                    a == "begin" and app == "jira" and kind == api._BUTTON
                    and re.fullmatch(r"create(?: issue| work item)?|创建(?:工单)?", name, re.I))]
            evidence = ""
            if kind == api._EDIT or role == "textbox":
                hints = " ".join((get(30013) or "",get(30011) or ""))
                if (get(30046) is True or "readonly=true" in aria or PROTECTED.search(hints)
                        or PROTECTED.search(name) or in_control):
                    actions = []
                elif nav:
                    actions = [a for a in actions if a in SEARCH]
                elif anchor and kind == api._EDIT and get(30010):
                    evidence = match_field(name, hints, role, node.property(api._VALUE), anchor,
                        editable="multiline=true" not in aria or bool(TITLE.fullmatch(name)),
                        context=main or form or bool(request.get("editor_route")), rect=bounds, viewport=window)
                    if evidence:
                        matches.append([*path,n])
                        name, actions = "Page title", ["fill"]
                    elif TITLE.fullmatch(name):
                        actions = []
                if not actions and name and not nav and not in_control and visible and not PROTECTED.search(hints+" "+name):
                    if name != anchor and len(unknown_fields) < 8:
                        unknown_fields.append(name[:72])
            if (visible and not nav and not hidden and not in_control and len(candidates) < 96 and button_candidate(
                    kind, role, bounds, window, actions, get(30010), get(30009), get(30031))):
                key = digest(([*path,n], kind, role, bounds, name, get(30011), get(30013), get(api._EXPAND_STATE)))
                candidates.append((key, bounds))
                if visual and request.get("key") == key:
                    node.method(1, w.ULONG)(node.ptr)
                    chosen = stack.enter_context(api.Interface(node.ptr))
            reveal_for = []
            if actions and not visible:
                reveal_for = [a for a in actions if a in {"reveal","expand","tab","fill","append","begin","submit",
                                                        "menu", *SEARCH}]
                actions = ["reveal"] if reveal_for else []
            if actions:
                ref = [*path, n]
                record = {"role":role or "control", "kind":kind, "label":name[:200], "actions":actions,
                          "visible":visible, "rect":list(bounds), "inside":main, "zone":zone(bounds, window)}
                if evidence:
                    record["evidence"] = evidence
                if reveal_for:
                    record["reveal_for"] = reveal_for
                if "expand" in reveal_for:
                    record["collapsed"] = True
                record["key"] = digest((ref, record, name, get(api._EXPAND_STATE)))
                if len(controls) < 120:
                    controls.append(record)
                else:
                    limited = True
                    # Long sidebars and diagrams must not crowd out the toolbar or editor.
                    if _priority(record) < 2:
                        worst = max(range(len(controls)), key=lambda i: _priority(controls[i]))
                        if _priority(controls[worst]) > _priority(record):
                            controls[worst] = record
                if request.get("key") == record["key"]:
                    node.method(1, w.ULONG)(node.ptr)
                    selected = stack.enter_context(api.Interface(node.ptr)), record
            if role in {"textbox","searchbox","combobox"} or kind in (api._EDIT, api._COMBO):
                if visible:
                    inputs.append(digest((name, node.property(api._VALUE) or "")))
                continue
            walk(node, [*path,n], main, status, nested or hidden, nav, form)

    with ExitStack() as stack:
        with api.cached_tree(automation, document, geometry=True) as root:
            walk(root, [])
        if anchor and len(matches) != 1:
            controls[:] = [c for c in controls if not c.get("evidence")]
        if not current():
            return refused("The Edge document changed.")
        for i, item in enumerate(controls, 1):
            item["id"] = i
        _, scroll = api._scroll_owner(automation, document, document, stack)
        if scroll:
            position = round(scroll.get(6, c.c_double).value, 2)
            page_scroll = {"role":"document", "label":"Page scroll", "actions":["scroll"], "id":len(controls)+1,
                           "visible":True, "key":digest((address,title,window,position))}
            controls.append(page_scroll)
        fingerprint = digest([address,title,controls,inputs,text,notices,links,window,candidates,masks,busy])
        if request["action"] == "inspect":
            return {"controls":controls, "panel_revision":fingerprint, "notices":notices[:6], "panel_title":title[:200],
                    "busy":busy, "field_matches":len(matches), "unknown_fields":unknown_fields,
                    "excerpt":"\n".join(text)[:4500], "links":links, "truncated":limited or len(links)>=512,
                    "visual_binding":request.get("_binding"), "task_tab":request.get("_tab"),
                    "visual_candidates":sum(not any(intersection(rect, m) for m in masks)
                                            for _,rect in candidates) if request.get("_binding") else 0}
        if anchor and request["action"] in {"fill","submit"} and (busy or len(matches) != 1):
            return refused("The editable field is loading, ambiguous or changed. Inspect again.")
        if visual:
            if request.get("revision") != fingerprint:
                return {"blocked":"The visual observation is stale. Inspect the page again."}
            capture = viewport_image(api, document, hwnd, current, request, window, masks, candidates)
            if request["action"] == "visual_capture":
                return capture
            return click_button(api, automation, hwnd, current, chosen, request, capture)
        if (scroll and request["action"] == "scroll" and request.get("key") == page_scroll["key"]
                and request.get("revision") == fingerprint and request.get("value") in ("up","down") and current()):
            direction = 3 if request["value"] == "down" else 0
            api.check(scroll.method(3, api._HRESULT, c.c_int, c.c_int)(scroll.ptr, 2, direction))
            return {"dispatched":True}
        if not selected or selected[1] not in controls or request.get("revision") != fingerprint:
            return refused("The page or control changed after observation. Inspect the page again.")
        return _apply(api, automation, hwnd, document, current, *selected, request)


def _priority(item):
    actions = set(item.get("reveal_for") or item["actions"])
    if actions & {"begin", "submit", "menu", *SEARCH, "fill", "append"}:
        return 0
    return 1 if actions & {"expand", "tab", "select"} else 2
