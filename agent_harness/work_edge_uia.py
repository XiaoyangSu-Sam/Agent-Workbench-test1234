"""Read a single approved Edge document through the Windows UI Automation COM interfaces."""
import ctypes
from ctypes import wintypes
from contextlib import ExitStack
from enum import IntEnum
from hashlib import sha256
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

if not __package__:  # The isolated -I helper imports only siblings from this installation.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from browser_targets import SIGN_IN_FAILURE, confluence_id, confluence_landing, editor_id, is_confluence, is_short_link, jira_key
    from edge_vision_capture import CaptureBlocked, Frame, capture_article, capture_batch
    from edge_image_ocr import _allowed, _capture
    from edge_controls import article_container, classify, portal, product
    from edge_actions import interact
else:
    from .browser_targets import SIGN_IN_FAILURE, confluence_id, confluence_landing, editor_id, is_confluence, is_short_link, jira_key
    from .edge_vision_capture import CaptureBlocked, Frame, capture_article, capture_batch
    from .edge_image_ocr import _allowed, _capture
    from .edge_controls import article_container, classify, portal, product
    from .edge_actions import interact

_POINTER = ctypes.c_void_p
_OUT = ctypes.POINTER(_POINTER)
_HRESULT = wintypes.LONG
_DESCENDANTS = 4
_DOCUMENT = 50030
_BUTTON, _COMBO, _EDIT, _LINK, _TEXT = 50000, 50003, 50004, 50005, 50020
_CONTROL_TYPE, _OFFSCREEN, _IS_PASSWORD, _ARIA_ROLE, _HEADING_LEVEL = 30003, 30022, 30019, 30101, 30173
_NAME, _ARIA_PROPERTIES, _EXPAND_STATE, _VALUE = 30005, 30102, 30070, 30045
_VT_INT, _VT_TEXT, _VT_BOOL = 3, 8, 11


# COM slot numbers include IUnknown. They match the Windows SDK UIAutomationClient.h interfaces.
class Automation(IntEnum):
    COMPARE = 3
    FROM_HANDLE = 6
    CONTROL_WALKER = 14
    CREATE_CACHE = 20
    PROPERTY_CONDITION = 23
    AND_CONDITION = 25


class Element(IntEnum):
    RUNTIME_ID = 4
    FIND_FIRST = 5
    FIND_ALL = 6
    BUILD_CACHE = 9
    PROPERTY = 10
    CACHED_PROPERTY = 12
    PATTERN = 14
    CACHED_CHILDREN = 19
    PROCESS = 20
    CONTROL_TYPE = 21
    LOCAL_ROLE = 22
    NAME = 23
    CLASS_NAME = 30
    PASSWORD = 35
    BOUNDS = 43
    CACHED_BOUNDS = 75


class TreeWalker(IntEnum):
    PARENT = 3
    FIRST_CHILD = 4
    NEXT_SIBLING = 6


def guid(value):
    return (ctypes.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


class _Record(ctypes.Structure):
    _fields_ = [("record", _POINTER), ("info", _POINTER)]


class _VariantData(ctypes.Union):
    _fields_ = [("integer", wintypes.LONG), ("boolean", ctypes.c_short), ("text", _POINTER), ("record", _Record)]


class _Variant(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("data", _VariantData)]


def check(result):
    if result < 0:
        raise OSError(f"Windows accessibility returned 0x{result & 0xFFFFFFFF:08X}")


def api(library, name, restype, *types):
    function = getattr(library, name)
    function.argtypes, function.restype = types, restype
    return function


class Interface:
    def __init__(self, ptr):
        self.ptr = ptr
        self.table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(_POINTER))).contents if ptr else None

    def __bool__(self):
        return bool(self.ptr)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self:
            self.method(2, wintypes.ULONG)(self.ptr)

    def method(self, slot, result, *types):
        return ctypes.WINFUNCTYPE(result, _POINTER, *types)(self.table[slot])

    def get(self, slot, result_type, types=(), args=()):
        value = result_type()
        method = self.method(slot, _HRESULT, *types, ctypes.POINTER(result_type))
        check(method(self.ptr, *args, ctypes.byref(value)))
        return value

    def interface(self, slot, types=(), args=()):
        return Interface(self.get(slot, _POINTER, types, args))

    def text(self, slot):
        value = self.get(slot, _POINTER)
        try:
            return ctypes.wstring_at(value) if value else ""
        finally:
            free_string(value)

    def property(self, identifier, *, cached=False):
        slot = Element.CACHED_PROPERTY if cached else Element.PROPERTY
        value = self.get(slot, _Variant, (ctypes.c_int,), (identifier,))
        try:
            if value.type == _VT_INT:
                return value.data.integer
            if value.type == _VT_BOOL:
                return bool(value.data.boolean)
            if value.type == _VT_TEXT and value.data.text:
                return ctypes.wstring_at(value.data.text)
            return None
        finally:
            clear_variant(ctypes.byref(value))


ole = ctypes.WinDLL("ole32", use_last_error=True)
oleacc = ctypes.WinDLL("oleacc", use_last_error=True)
oleaut = ctypes.WinDLL("oleaut32", use_last_error=True)
free_string = api(oleaut, "SysFreeString", None, _POINTER)
clear_variant = api(oleaut, "VariantClear", _HRESULT, ctypes.POINTER(_Variant))
initialize = api(ole, "CoInitializeEx", _HRESULT, _POINTER, wintypes.DWORD)
uninitialize = api(ole, "CoUninitialize", None)
create_instance = api(ole, "CoCreateInstance", _HRESULT, _POINTER, _POINTER, wintypes.DWORD, _POINTER, _OUT)
accessible_window = api(oleacc, "AccessibleObjectFromWindow", _HRESULT, wintypes.HWND, wintypes.DWORD, _POINTER, _OUT)
_UIA_CLSID = guid("FF48DBA4-60EF-4201-AA87-54103EEF594E")
_UIA_ID = guid("30CBE57D-D9D0-452A-AB13-7AC5AC4825EE")
_VALUE_ID = guid("A94CD8B1-0844-4CD6-9D2D-640537AB39E9")
_SCROLL_ITEM_ID = guid("B488300F-D015-4F19-9C29-BB595E3645EF")
_SCROLL_ID = guid("88F4D42A-E881-459D-A77C-73BBBB7E02DC")
_ACCESSIBLE_ID = guid("618736E0-3C3D-11CF-810C-00AA00389B71")


def condition(automation, property_id, value):
    option = _Variant()
    if isinstance(value, bool):
        option.type, option.data.boolean = _VT_BOOL, -1 if value else 0
    else:
        option.type, option.data.integer = _VT_INT, value
    return automation.interface(Automation.PROPERTY_CONDITION, (ctypes.c_int, _Variant), (property_id, option))


def find_first(element, condition):
    return element.interface(Element.FIND_FIRST, (ctypes.c_int, _POINTER), (_DESCENDANTS, condition.ptr))


def document_url(document):
    if document:
        with document.interface(Element.PATTERN, (ctypes.c_int, _POINTER), (10002, _VALUE_ID)) as value:
            if value:
                return value.text(4)  # IUIAutomationValuePattern::get_CurrentValue
    return ""


def origin(url):
    return url.scheme, url.hostname, url.port or (443 if url.scheme == "https" else 80)


def matches_item(expected, address):
    if origin(urlsplit(address)) != origin(urlsplit(expected)):
        return False
    if key := jira_key(expected):
        return key == jira_key(address)
    if editor_id(expected) or urlsplit(expected).path.endswith("/pages/editpage.action"):
        return bool(editor_id(expected) and editor_id(expected) == editor_id(address))
    if portal(expected) and not is_confluence(expected):
        return urlsplit(expected).path.rstrip("/") == urlsplit(address).path.rstrip("/")
    return is_confluence(expected) and confluence_landing(expected, address)


def allowed_transition(expected, address, action):
    if (not action or origin(urlsplit(address)) != origin(urlsplit(expected))
            or product(address) != product(expected) or not product(address)):
        return False
    if editor_id(address) or urlsplit(address).path.endswith("/pages/editpage.action"):
        return bool(action == "begin" and editor_id(address) and editor_id(address) == confluence_id(expected))
    if editor_id(expected):
        return action == "submit" and editor_id(expected) == confluence_id(address)
    if action == "submit" and is_confluence(expected):
        return confluence_landing(expected, address)
    if action in {"search", "open_search", "history", "begin"}:
        return portal(address)
    return bool(action == "submit" and (jira_key(address) or is_confluence(address)))


def top_level_document(automation, window, document):
    with automation.interface(Automation.CONTROL_WALKER) as walker, ExitStack() as stack:
        element = document
        for _ in range(40):
            element = stack.enter_context(walker.interface(TreeWalker.PARENT, (_POINTER,), (element.ptr,)))
            if not element or element.get(Element.CONTROL_TYPE, ctypes.c_int).value == _DOCUMENT:
                return False
            if automation.get(Automation.COMPARE, wintypes.BOOL, (_POINTER, _POINTER),
                              (window.ptr, element.ptr)).value:
                return True
        return False


def _hosted_document(automation, window, document):
    """Distinguish a live Edge content pane from a stale document directly parented to the HWND."""
    with automation.interface(Automation.CONTROL_WALKER) as walker, ExitStack() as stack:
        node, content, frame = document, False, False
        left, top, right, bottom = _bounds(document)
        for level in range(40):
            node = stack.enter_context(walker.interface(TreeWalker.PARENT, (_POINTER,), (node.ptr,)))
            if not node:
                return None
            if _same(automation, window, node):
                if level == 0:
                    return False
                return True if content and frame else None
            if node.property(_OFFSCREEN) or node.get(Element.CONTROL_TYPE, ctypes.c_int).value == _DOCUMENT:
                return None
            name = node.text(Element.CLASS_NAME)
            if name == "MultiContentsView":
                x, y, x2, y2 = _bounds(node)
                content = x <= left < right <= x2 and y <= top < bottom <= y2
            if name == "BrowserView":
                frame = True
    return None


def visible_document(automation, window, in_view, stack, *, strict=False):
    # Edge sometimes exposes two top-level documents as onscreen while switching tabs.
    # Never accept an embedded frame or guess which of two equally named pages is active.
    with window.interface(Element.FIND_ALL, (ctypes.c_int, _POINTER), (_DESCENDANTS, in_view.ptr)) as elements:
        count = elements.get(3, ctypes.c_int).value
        if count > 64:
            return None
        candidates = []
        for index in range(count):
            doc = stack.enter_context(elements.interface(4, (ctypes.c_int,), (index,)))
            if top_level_document(automation, window, doc):
                candidates.append(doc)
        if strict and len(candidates) == 1:
            name = candidates[0].text(Element.NAME).strip().casefold()
            if not name or not window.text(Element.NAME).strip().casefold().startswith(name):
                return None
        if len(candidates) > 1:
            if strict:
                # A background tab may still advertise IsOffscreen=False. Never use a title alone
                # for pixels, or accept a split view, another pane or an unfamiliar hierarchy.
                hosted = [_hosted_document(automation, window, d) for d in candidates]
                if None in hosted or hosted.count(True) != 1:
                    return None
                active = candidates[hosted.index(True)]
            title = window.text(Element.NAME).strip().casefold()
            candidates = [d for d in candidates if (name := d.text(Element.NAME).strip().casefold())
                          and title.startswith(name)]
            if strict and (len(candidates) != 1 or candidates[0] is not active):
                return None
        return candidates[0] if len(candidates) == 1 else None


def document_rows(document, walker):
    rows = []
    remaining = 1800

    def visit(parent, depth):
        nonlocal remaining
        if depth > 25:
            return
        child = walker.interface(TreeWalker.FIRST_CHILD, (_POINTER,), (parent.ptr,))
        while child:
            with child:
                if not remaining or len(rows) >= 360:
                    return
                remaining -= 1
                control = child.get(Element.CONTROL_TYPE, ctypes.c_int).value
                if control not in {_EDIT, _COMBO, _DOCUMENT} and not child.get(Element.PASSWORD, wintypes.BOOL).value:
                    role = child.property(_ARIA_ROLE) or child.text(Element.LOCAL_ROLE)
                    kind = role if role in {"heading", "alert"} else {
                        _TEXT: "text", _LINK: "link", _BUTTON: "button",
                    }.get(control)
                    name = " ".join(child.text(Element.NAME).split()) if kind else ""
                    if name:
                        row = {"kind": kind, "name": name[:1600]}
                        if kind == "heading":
                            level = child.property(_HEADING_LEVEL)
                            if isinstance(level, int) and 80051 <= level <= 80059:
                                row["level"] = level - 80050
                        rows.append(row)
                    else:
                        visit(child, depth + 1)
                child = walker.interface(TreeWalker.NEXT_SIBLING, (_POINTER,), (child.ptr,))

    visit(document, 0)
    return rows


def cached_tree(automation, document, *, geometry=False):
    # One browser round trip instead of a COM call per property per node.
    with automation.interface(Automation.CREATE_CACHE) as cache:
        properties = (_CONTROL_TYPE, _NAME, _IS_PASSWORD, _ARIA_ROLE, _ARIA_PROPERTIES, _HEADING_LEVEL, _EXPAND_STATE,
                      30011)  # AutomationId can identify rendered Confluence content containers.
        if geometry:
            properties += (30001, _OFFSCREEN, 30013, 30010, 30004, 30009, 30028, 30031, 30046)  # Includes focusable and Invoke.
        for prop in properties:
            check(cache.method(3, _HRESULT, ctypes.c_int)(cache.ptr, prop))  # AddProperty
        check(cache.method(7, _HRESULT, ctypes.c_int)(cache.ptr, 7))  # put_TreeScope(TreeScope_Subtree)
        return document.interface(Element.BUILD_CACHE, (_POINTER,), (cache.ptr,))


def cached_children(parent):
    with parent.interface(Element.CACHED_CHILDREN) as children:
        if children:
            for index in range(children.get(3, ctypes.c_int).value):
                with children.interface(4, (ctypes.c_int,), (index,)) as item:
                    yield item


def read_article(automation, document, hwnd, ocr, current):
    """Walk the approved document's control view, preferring the main/article landmark."""
    remaining = 25000
    scoped = False
    images = 0
    rows, links, gaps = [], [], set()
    excluded = {"navigation", "banner", "complementary", "contentinfo", "toolbar", "dialog", "menu",
                "menubar", "form", "search", "tree", "tablist", "textbox", "searchbox", "combobox", "status"}

    def capture_image(node, name):
        nonlocal images
        if ocr and images < 4:
            bounds = node.get(Element.BOUNDS, wintypes.RECT)
            area = document.get(Element.BOUNDS, wintypes.RECT)
            def fits(rect):
                return (area.left <= rect.left < rect.right <= area.right
                        and area.top <= rect.top < rect.bottom <= area.bottom)
            if bounds.right - bounds.left >= 80 and bounds.bottom - bounds.top >= 32:
                images += 1
                if not fits(bounds) and current():
                    # Scroll this specific image only. No keyboard, mouse or global focus operation.
                    with node.interface(Element.PATTERN, (ctypes.c_int, _POINTER), (10017, _SCROLL_ITEM_ID)) as scroll:
                        if scroll and scroll.method(3, _HRESULT)(scroll.ptr) == 0:
                            time.sleep(.35)
                            bounds = node.get(Element.BOUNDS, wintypes.RECT)
                if fits(bounds) and current():
                    if __package__:
                        from .edge_image_ocr import recognize_image
                    else:
                        from edge_image_ocr import recognize_image
                    rect = (bounds.left, bounds.top, bounds.right, bounds.bottom)
                    if text := recognize_image(hwnd, rect):
                        after = node.get(Element.BOUNDS, wintypes.RECT)
                        if rect == (after.left, after.top, after.right, after.bottom) and current():
                            gaps.add("Image text is an OCR estimate. Verify diagrams visually.")
                            return "ocr", "[Image OCR] " + text
        gaps.add("Text extraction included only the available labels for some images.")
        return "image", "[Image] " + name if name else ""

    def walk(parent, depth, in_article=False, *, link_only=False):
        nonlocal remaining, scoped
        if depth > 90:
            gaps.add("The article exceeded the nesting limit.")
            return
        for node in cached_children(parent):
            if remaining <= 0:
                gaps.add("The article exceeded the accessibility node limit.")
                return
            remaining -= 1
            control = node.property(_CONTROL_TYPE, cached=True)
            role = node.property(_ARIA_ROLE, cached=True) or ""
            if control in {_EDIT, _COMBO} or node.property(_IS_PASSWORD, cached=True) or role in excluded:
                continue
            # A title can live in a main landmark while a separate sibling owns the actual body.
            name = " ".join((node.property(_NAME, cached=True) or "").split())
            main = in_article or article_container(role, name, node.property(30011, cached=True))
            scoped |= main
            if control == _DOCUMENT:
                if main:
                    gaps.add("An embedded document was excluded.")
                continue
            if main and (role == "progressbar" or "busy=true" in (node.property(_ARIA_PROPERTIES, cached=True) or "")):
                gaps.add("The article was still loading.")
            if (main and node.property(_EXPAND_STATE, cached=True) == 0
                    and classify(control, role, name, 0, True, "confluence") not in (["menu"], ["open_search"])):
                gaps.add("Collapsed content was not opened.")
            if control == _LINK and name and len(links) < 512:
                address = node.property(_VALUE)
                if address:
                    links.append((main, {"title": name[:200], "url": address}))
            if link_only:
                if main and (control == 50006 or role == "img"):
                    gaps.add("An image inside a table or list was excluded.")
                walk(node, depth + 1, main, link_only=True)
                continue
            if control == _BUTTON:
                continue
            kind = ""
            if role == "row":
                cells = [(" ".join((cell.property(_NAME, cached=True) or "").split()))
                         for cell in cached_children(node)
                         if cell.property(_ARIA_ROLE, cached=True) in {"cell", "gridcell", "rowheader", "columnheader"}]
                if any(cells):
                    kind, name = "table_row", " | ".join(cells)
            elif role == "listitem" and name:
                kind, name = "list_item", "- " + name
            elif role in {"heading", "alert"}:
                kind = role
            elif control == 50006 or role == "img":
                if not main:
                    continue
                try:
                    kind, name = capture_image(node, name)
                except OSError:
                    gaps.add("Image recognition was unavailable.")
                    continue
            elif control in {_LINK, _TEXT}:
                kind = "link" if control == _LINK else "text"
            if kind and name:
                row = {"kind": kind, "name": name}
                if kind == "heading":
                    level = node.property(_HEADING_LEVEL, cached=True)
                    if isinstance(level, int) and 80051 <= level <= 80059:
                        row["level"] = level - 80050
                rows.append((main, row))
                if kind in {"list_item", "table_row"}:
                    walk(node, depth + 1, main, link_only=True)
            elif not kind or not name:
                walk(node, depth + 1, main)

    with cached_tree(automation, document) as root:
        if "busy=true" in (root.property(_ARIA_PROPERTIES, cached=True) or ""):
            gaps.add("The article was still loading.")
        walk(root, 0)
    if not scoped:
        gaps.add("The article boundary could not be identified.")
    visible = [row for inside, row in rows if inside or not scoped or row["kind"] == "alert"]
    return {"rows": visible, "links": [link for inside, link in links if inside or not scoped], "gaps": sorted(gaps)}


_BARS = {"navigation", "banner", "complementary", "contentinfo", "toolbar", "menubar"}
_UNSAFE_ROLES = _BARS | {
    "search", "tree",
    "tablist", "form", "textbox", "searchbox", "combobox", "listbox", "spinbutton", "slider", "checkbox",
    "radio", "radiogroup", "button", "switch", "application", "iframe", "document",
}
_LOGIN = re.compile(r"^\s*(?:(?:sign[- ]?in|log[- ]?in|verify your identity|enter your password|"
                    r"multi[- ]factor authentication|access denied|you need access)\b|登录|登入|身份验证|无权访问)", re.I)


def _bounds(node, cached=False):
    r = node.get(Element.CACHED_BOUNDS if cached else Element.BOUNDS, wintypes.RECT)
    return r.left, r.top, r.right, r.bottom


def _same(automation, first, second):
    return automation.get(Automation.COMPARE, wintypes.BOOL, (_POINTER, _POINTER), (first.ptr, second.ptr)).value


def _identity(node):
    """Compare opaque UIA identities locally. Never use tab labels, ordering or URLs as handles."""
    array = node.get(Element.RUNTIME_ID, _POINTER)
    if not array:
        raise OSError("Missing UI Automation identity.")
    try:
        if api(oleaut, "SafeArrayGetDim", ctypes.c_uint, _POINTER)(array) != 1:
            raise OSError("Unexpected identity format.")
        bounds = []
        for method in ("SafeArrayGetLBound", "SafeArrayGetUBound"):
            bound = wintypes.LONG()
            check(api(oleaut, method, _HRESULT, _POINTER, ctypes.c_uint, ctypes.POINTER(wintypes.LONG))(
                array, 1, ctypes.byref(bound)))
            bounds.append(bound.value)
        length = bounds[1] - bounds[0] + 1
        if not 1 <= length <= 64 or api(oleaut, "SafeArrayGetElemsize", ctypes.c_uint, _POINTER)(array) != 4:
            raise OSError("Unexpected identity length.")
        data = _POINTER()
        check(api(oleaut, "SafeArrayAccessData", _HRESULT, _POINTER, _OUT)(array, ctypes.byref(data)))
        try:
            return sha256(ctypes.string_at(data, length * 4)).hexdigest()
        finally:
            api(oleaut, "SafeArrayUnaccessData", _HRESULT, _POINTER)(array)
    finally:
        api(oleaut, "SafeArrayDestroy", _HRESULT, _POINTER)(array)


def _native_tabs(automation, window, pid, stack, *, lookup=None):
    # Restrict discovery to the native tab strip. Never take a close control from a web document.
    with condition(automation, _CONTROL_TYPE, 50018) as strips, window.interface(
            Element.FIND_ALL, (ctypes.c_int, _POINTER), (_DESCENDANTS, strips.ptr)) as groups:
        count = groups.get(3, ctypes.c_int).value
        if count > 64:
            return {}, None
        containers = []
        for index in range(count):
            group = stack.enter_context(groups.interface(4, (ctypes.c_int,), (index,)))
            if (group.text(Element.CLASS_NAME) == "EdgeTabContainerImpl"
                    and group.get(Element.PROCESS, ctypes.c_int).value == pid
                    and top_level_document(automation, window, group)):
                containers.append(group)
    if len(containers) != 1:
        return {}, None
    selected, ids = None, []
    with condition(automation, _CONTROL_TYPE, 50019) as items, containers[0].interface(
            Element.FIND_ALL, (ctypes.c_int, _POINTER), (2, items.ptr)) as tabs:
        count = tabs.get(3, ctypes.c_int).value
        if not 1 <= count <= 100:
            return {}, None
        for index in range(count):
            tab = stack.enter_context(tabs.interface(4, (ctypes.c_int,), (index,)))
            if tab.text(Element.CLASS_NAME) != "EdgeTab" or tab.get(Element.PROCESS, ctypes.c_int).value != pid:
                return {}, None
            ids.append(_identity(tab))
            if lookup is not None:
                lookup[ids[-1]] = tab
            if tab.property(30079) is True:  # SelectionItem.IsSelected
                if selected or tab.property(_OFFSCREEN) is not False:
                    return {}, None
                selected, active = tab, ids[-1]
    if not selected or len(set(ids)) != count:
        return {}, None
    return {"ids": ids, "active": active}, selected


def _workbench_identity(document):
    if not document:
        return ""
    url = document_url(document)
    parts = urlsplit(url)
    if (parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}
            and parts.path in {"", "/"} and parts.username is None):
        return sha256((_identity(document) + url).encode()).hexdigest()
    return ""


def _select_task(automation, window, pid, in_view, pair, stack, *, review=None):
    """Select only within the tab pair created by this workbench. Never bring another window forward."""
    items = {}
    state, active = _native_tabs(automation, window, pid, stack, lookup=items)
    if not active or pair["task"] not in items:
        return False
    if not review and state["active"] == pair["task"]:
        return True
    source, destination = pair["source"], pair["task"]
    if review:
        source, destination = destination, source
    if state["active"] != source or not pair["workbench"] or destination not in items or source == destination:
        return False
    with items[destination].interface(Element.PATTERN, (ctypes.c_int, _POINTER),
                                        (10010, guid("a8efa66a-0fda-421a-9194-38021f3578ea"))) as select:
        doc = visible_document(automation, window, in_view, stack, strict=True)
        if not select or not doc:
            return False
        if review:
            hwnd, expected = review
            foreground = ctypes.windll.user32.GetForegroundWindow
            foreground.restype = wintypes.HWND
            if (document_url(doc) != expected or not items[destination].text(Element.NAME).startswith("Agent Lab")
                    or foreground() != hwnd):
                return False
        elif _workbench_identity(doc) != pair["workbench"]:
            return False
        if _native_tabs(automation, window, pid, stack)[0] != state:
            return False
        if review and (foreground() != hwnd or document_url(doc) != expected):
            return False
        check(select.method(3, _HRESULT)(select.ptr))
    for _ in range(10):
        time.sleep(.08)
        fresh, selected = _native_tabs(automation, window, pid, stack)
        if selected and fresh["active"] == destination:
            if not review:
                return True
            shown = visible_document(automation, window, in_view, stack, strict=True)
            return _workbench_identity(shown) == pair["workbench"]
        if not selected or fresh["active"] != source:
            return False
    return False


def _close_selected_tab(automation, window, pid, document, address, in_view, proof, stack):
    """Invoke a single native tab's child button. Never issue a window command or a shortcut."""
    state, tab = _native_tabs(automation, window, pid, stack)
    if not tab or state["active"] != proof["active"] or not set(proof["prior"]).issubset(state["ids"]):
        return False
    if not proof["prior"] or state["active"] in proof["prior"] or _identity(document) != proof["document"]:
        return False
    with condition(automation, _CONTROL_TYPE, _BUTTON) as buttons, tab.interface(
            Element.FIND_ALL, (ctypes.c_int, _POINTER), (2, buttons.ptr)) as children:
        matches = []
        for index in range(children.get(3, ctypes.c_int).value):
            button = stack.enter_context(children.interface(4, (ctypes.c_int,), (index,)))
            if (button.text(Element.CLASS_NAME) == "EdgeTabCloseButton"
                    and button.get(Element.PROCESS, ctypes.c_int).value == pid
                    and button.property(_OFFSCREEN) is False and button.property(30010) is True):
                matches.append(button)
    if len(matches) != 1:
        return False
    with matches[0].interface(Element.PATTERN, (ctypes.c_int, _POINTER),
                              (10000, guid("fb377fbe-8ea6-46d5-9c73-6499642d3059"))) as invoke:
        if not invoke:
            return False
        current = visible_document(automation, window, in_view, stack, strict=True)
        if (not current or not _same(automation, document, current) or document_url(current) != address
                or sha256(address.encode()).hexdigest() != proof["address"]):
            return False
        fresh, active = _native_tabs(automation, window, pid, stack)
        if not active or fresh != state or not _same(automation, tab, active):
            return False
        check(invoke.method(3, _HRESULT)(invoke.ptr))
        return True


def _layout(automation, document, stack, terms=()):
    """Locate one strong article boundary and all visible areas outside its subtree."""
    landmarks, elements = {}, []
    excluded, bars, images = [], [], []
    anchors = []
    count = 0

    def walk(parent, path):
        nonlocal count
        for index, node in enumerate(cached_children(parent)):
            count += 1
            if count > 25000 or len(path) > 90:
                raise CaptureBlocked("The accessibility tree was too large to verify the image boundaries.")
            key = path + (index,)
            role = node.property(_ARIA_ROLE, cached=True) or ""
            kind = node.property(_CONTROL_TYPE, cached=True)
            if node.property(_IS_PASSWORD, cached=True) or role in {
                    "alertdialog", "dialog", "menu", "tooltip", "alert", "progressbar"}:
                raise CaptureBlocked("An overlay, password field or loading indicator prevented a visual read.")
            if role == "heading":
                name = node.property(_NAME, cached=True) or ""
                if _LOGIN.match(name) or SIGN_IN_FAILURE.match(name):
                    raise CaptureBlocked("A sign-in or access message prevented a visual read.")
            bounds = _bounds(node, True)
            unsafe = role in _UNSAFE_ROLES or kind in {_DOCUMENT, _EDIT, _COMBO, _BUTTON, 50002, 50013}
            if bounds[2] > bounds[0] and bounds[3] > bounds[1]:
                if unsafe:
                    excluded.append(bounds)
                    if role in _BARS:
                        bars.append(bounds)
                else:
                    elements.append((key, bounds))
                    if terms and (kind == _TEXT or role in {"heading", "img", "row"}):
                        text = (node.property(_NAME, cached=True) or "").casefold()
                        matches = sum(t in text for t in terms)
                        if matches:
                            anchors.append((key, bounds, matches * (20 if role == "heading" else 5)))
                    if kind == 50006 or role == "img":
                        images.append((key, bounds))
                        anchors.append((key, bounds, 2))
            elif unsafe and not node.property(_OFFSCREEN, cached=True):
                raise CaptureBlocked("A sensitive element had no verifiable boundary.")
            if unsafe:
                continue
            if role in {"main", "article"}:
                if role in landmarks:
                    raise CaptureBlocked("More than one article region was found.")
                node.method(1, wintypes.ULONG)(node.ptr)  # Keep this node until the snapshot is released.
                landmarks[role] = key, stack.enter_context(Interface(node.ptr))
            walk(node, key)

    with cached_tree(automation, document, geometry=True) as root:
        walk(root, ())
    if not landmarks:
        raise CaptureBlocked("Edge did not expose an article or main region.")
    path, article = landmarks.get("article") or landmarks["main"]
    if "main" in landmarks and path[:len(landmarks["main"][0])] != landmarks["main"][0]:
        raise CaptureBlocked("The article did not belong to the main page region.")
    for key, bounds in elements:
        if key[:len(path)] != path and path[:len(key)] != key:
            excluded.append(bounds)
    markers = tuple(((l+r)//2, (t+b)//2, weight) for key, (l,t,r,b), weight in anchors if key[:len(path)] == path)
    return article, tuple(excluded), tuple(bars), tuple(bounds for key, bounds in images if key[:len(path)] == path), markers


def _scroll_owner(automation, document, article, stack):
    """Select only the article's own scroll pattern or a verified direct ancestor."""
    with automation.interface(Automation.CONTROL_WALKER) as walker:
        node = article
        for _ in range(92):
            if not node:
                break
            if node.property(30034):  # IsScrollPatternAvailable
                scroll = stack.enter_context(node.interface(Element.PATTERN, (ctypes.c_int, _POINTER), (10004, _SCROLL_ID)))
                if scroll and scroll.get(10, wintypes.BOOL).value:  # CurrentVerticallyScrollable
                    return node, scroll
            if _same(automation, node, document):
                return None, None
            node = stack.enter_context(walker.interface(TreeWalker.PARENT, (_POINTER,), (node.ptr,)))
    raise CaptureBlocked("The article scroll region could not be verified.")


def _vision(automation, document, hwnd, owner_pid, title, current, plan=None):
    user = ctypes.windll.user32
    handle = wintypes.HWND(hwnd)
    user.GetLastActivePopup.restype = wintypes.HWND

    def verify():
        pid = wintypes.DWORD()
        if not _allowed():
            raise CaptureBlocked("Edge screenshot policy could not be verified or does not allow capture.")
        if (not user.GetWindowThreadProcessId(handle, ctypes.byref(pid)) or pid.value != owner_pid
                or not user.IsWindowEnabled(handle) or user.GetLastActivePopup(handle) != hwnd
                or not user.IsWindowVisible(handle) or user.IsIconic(handle)
                or not current() or document.text(Element.NAME) != title):
            raise CaptureBlocked("The selected Edge page changed or a popup appeared. No images were retained.")

    with ExitStack() as stack:
        verify()
        article, *_ = _layout(automation, document, stack)
        owner, scroll = _scroll_owner(automation, document, article, stack)

        def snapshot():
            verify()
            with ExitStack() as frame:
                active, excluded, bars, images, anchors = _layout(automation, document, frame, (plan or {}).get("terms", ()))
                if not _same(automation, active, article) or _bounds(active, True) != _bounds(article):
                    raise CaptureBlocked("The article changed during the visual read.")
                view = Frame(_bounds(document), _bounds(article), excluded,
                             _bounds(owner) if owner else None,
                             scroll.get(6, ctypes.c_double).value if scroll else 0,
                             scroll.get(8, ctypes.c_double).value if scroll else 100,
                             owner is article, bars, images, anchors)
                verify()
                return view

        def move(percent):
            verify()
            # IUIAutomationScrollPattern::SetScrollPercent leaves horizontal position unchanged.
            check(scroll.method(4, _HRESULT, ctypes.c_double, ctypes.c_double)(scroll.ptr, -1, percent))
            time.sleep(.32)

        render = lambda rect: _capture(hwnd, rect, owner_pid)
        return capture_batch(snapshot, move, render, plan) if plan else capture_article(snapshot, move, render)


def probe(hwnd, owner_pid, expected, read_content, *, ocr=False, vision=False, plan=None, interaction=None,
          tab_state=False, close_tab=None, exact_document=False, pair=None, review=False):
    check(initialize(None, 2))
    try:
        pointer = _POINTER()
        check(create_instance(_UIA_CLSID, None, 1, _UIA_ID, ctypes.byref(pointer)))
        with Interface(pointer) as automation, ExitStack() as stack:
            window = stack.enter_context(automation.interface(Automation.FROM_HANDLE, (wintypes.HWND,), (hwnd,)))
            if (not window or window.get(Element.PROCESS, ctypes.c_int).value != owner_pid
                    or window.text(Element.CLASS_NAME) != "Chrome_WidgetWin_1"):
                return {"closed": True}
            tabs = {}
            if tab_state:
                try:
                    tabs, _ = _native_tabs(automation, window, owner_pid, stack)
                except OSError:
                    pass  # Optional cleanup must never block a read.
            document_type = stack.enter_context(condition(automation, _CONTROL_TYPE, _DOCUMENT))
            visible = stack.enter_context(condition(automation, _OFFSCREEN, False))
            in_view = stack.enter_context(automation.interface(Automation.AND_CONDITION, (_POINTER, _POINTER),
                                                              (document_type.ptr, visible.ptr)))
            if review:
                return {"review":bool(pair and _select_task(automation, window, owner_pid, in_view, pair, stack,
                                                             review=(hwnd, expected)))}
            if pair and not _select_task(automation, window, owner_pid, in_view, pair, stack):
                return {"target": False, "other_site": False}
            document = visible_document(automation, window, in_view, stack, strict=vision)
            if not document:
                pointer = _POINTER()
                if accessible_window(hwnd, 0xFFFFFFFC, _ACCESSIBLE_ID, ctypes.byref(pointer)) >= 0 and pointer:
                    stack.enter_context(Interface(pointer))
                for _ in range(8):
                    time.sleep(.15)
                    document = visible_document(automation, window, in_view, stack, strict=vision)
                    if document:
                        break
            address = document_url(document)
            current = urlsplit(address)
            if current.scheme not in {"http", "https"} or current.username is not None:
                return {"tabs": tabs} if tabs else {}
            result = {"url": address, "target": False}
            matching = (expected == address if exact_document else
                        matches_item(expected, address) or allowed_transition(expected, address, (interaction or {}).get("after")))
            if not matching:
                # A user may have selected an unrelated tab. Never return its URL or title.
                if tabs and (source := _workbench_identity(document)):
                    tabs["workbench"] = source
                return {"target": False, "tabs": tabs, "other_site": origin(current) != origin(urlsplit(expected)),
                        "sign_in": bool(re.search(r"/(?:login|sso|signin|oauth2?|mfa)(?:[./]|$)", current.path, re.I))}

            with condition(automation, _IS_PASSWORD, True) as password, automation.interface(
                    Automation.AND_CONDITION, (_POINTER, _POINTER), (password.ptr, visible.ptr)) as visible_password:
                with find_first(document, visible_password) as password_field:
                    title = document.text(Element.NAME)
                    if SIGN_IN_FAILURE.match(title):
                        return {**result, "sign_in": True, "sign_in_failed": True}
                    if password_field or re.match(r"^\s*(?:(?:sign in|log in|verify your identity)\b|登录|登入|身份验证)", title, re.I):
                        return {**result, "sign_in": True}
            result["target"] = True
            if close_tab is not None:
                return {"invoked": _close_selected_tab(automation, window, owner_pid, document, address,
                                                       in_view, close_tab, stack)}
            if tabs:
                try:
                    result["tabs"] = {**tabs, "document": _identity(document),
                                      "address": sha256(address.encode()).hexdigest()}
                except OSError:
                    pass
            if read_content:
                def still_current():
                    with ExitStack() as check_stack:
                        active = visible_document(automation, window, in_view, check_stack, strict=vision)
                        return bool(active and document_url(active) == address and automation.get(
                            Automation.COMPARE, wintypes.BOOL, (_POINTER, _POINTER), (document.ptr, active.ptr)).value)

                if interaction is not None:
                    try:
                        visual = interaction.get("action") == "visual_capture" or interaction.get("visual")
                        if exact_document:
                            interaction = {**interaction, "_document":True}
                        if interaction.get("action") == "inspect" or visual or interaction.get("binding"):
                            try:
                                native, _ = _native_tabs(automation, window, owner_pid, stack)
                                tab = native.get("active")
                                binding = sha256((tab+_identity(document)).encode()).hexdigest() if tab else None
                            except OSError:
                                tab = binding = None
                            if interaction.get("binding") and interaction["binding"] != binding:
                                return {**result, "blocked":"The selected tab or document changed.", "input_sent":False}
                            if visual and (not binding or interaction.get("binding") != binding):
                                raise OSError("The selected tab or document changed.")
                            interaction = {**interaction, "_tab":tab, "_binding":binding, "_pid":owner_pid}
                        detail = interact(sys.modules[__name__], automation, document, hwnd, address, still_current, interaction)
                    except (OSError, ValueError) as exc:
                        # Only surface fixed diagnostics. Never forward arbitrary system or page strings.
                        reason = str(exc)
                        if reason in {"The approved field lost focus.", "The active window or input state changed.",
                                      "The original title or draft has changed.", "The field did not retain the intended text.",
                                      "Control does not implement this operation.", "This control is no longer collapsed."}:
                            detail = {"blocked":reason + " Inspect the current page."}
                        else:
                            detail = {"blocked":"Edge could not verify this control, focus or action. Inspect the current page."}
                    return {**result, **detail}
                if exact_document or is_confluence(expected):
                    result["exact_document"] = exact_document
                    article = read_article(automation, document, hwnd, ocr and not vision, still_current)
                    if vision:
                        try:
                            if is_short_link(expected) or _LOGIN.match(title):
                                raise CaptureBlocked("Confirm the final article URL before requesting images.")
                            images = _vision(automation, document, hwnd, owner_pid, title, still_current, plan)
                            if read_article(automation, document, hwnd, False, still_current) != article:
                                raise CaptureBlocked("The article text changed during capture. Retry on a stable page.")
                        except CaptureBlocked as exc:
                            images = {"vision_tiles": [], "vision_gaps": [str(exc)]}
                        except OSError:
                            images = {"vision_tiles": [], "vision_gaps": ["Edge could not verify the article views."]}
                        article.update(images)
                else:
                    with automation.interface(Automation.CONTROL_WALKER) as walker:
                        article = {"rows": document_rows(document, walker)}
                if not still_current():
                    return {}
                return {**result, "title": title, **article}
            return result
    finally:
        uninitialize()


if __name__ == "__main__":
    if hasattr(ctypes.windll.user32, "SetProcessDpiAwarenessContext"):
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    exact_document = sys.argv[4].startswith("document_")
    mode = sys.argv[4].removeprefix("document_")
    pair = None
    if mode.startswith("paired_"):
        mode = mode.removeprefix("paired_")
        envelope = json.load(sys.stdin)
        pair, payload = envelope["pair"], envelope["value"]
    else:
        payload = json.load(sys.stdin) if mode in {"vision_batch", "interaction", "close_tab"} else None
    try:
        result = probe(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], mode in {"read", "ocr", "vision", "vision_batch", "interaction"},
                       ocr=mode == "ocr", vision=mode in {"vision", "vision_status", "vision_batch", "interaction"},
                       plan=payload if mode == "vision_batch" else None, interaction=payload if mode == "interaction" else None,
                       exact_document=exact_document, tab_state=mode == "tabs", pair=pair, review=mode == "review",
                       close_tab=payload if mode == "close_tab" else None)
    except OSError:
        # UIA can invalidate an element as Edge activates a tab. Only the opening status loop retries.
        if mode not in {"status", "tabs", "close_tab"}:
            raise
        result = {}
    print(json.dumps(result))
