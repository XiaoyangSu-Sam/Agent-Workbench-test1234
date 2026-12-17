"""Windows input restricted to a verified control inside one foreground Edge document."""
import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
import time


class Mouse(c.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", w.WPARAM)]


class Keyboard(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD), ("time", w.DWORD), ("extra", w.WPARAM)]


class Payload(c.Union):
    _fields_ = [("mouse", Mouse), ("key", Keyboard)]


class Input(c.Structure):
    _fields_ = [("kind", w.DWORD), ("payload", Payload)]


def key(code, up=False, unicode=False):
    value = Keyboard(0 if unicode else code, code if unicode else 0, (4 if unicode else 0) | (2 if up else 0), 0, 0)
    return Input(1, Payload(key=value))


def send(events):
    items = (Input * len(events))(*events)
    if c.windll.user32.SendInput(len(events), items, c.sizeof(Input)) != len(events):
        raise OSError("Windows did not accept the complete action.")


def mouse(flags):
    return Input(0, Payload(mouse=Mouse(0, 0, 0, flags, 0, 0)))


def foreground(hwnd, current):
    user = c.windll.user32
    user.GetForegroundWindow.restype = w.HWND
    if user.GetForegroundWindow() != hwnd:
        user.SetForegroundWindow(w.HWND(hwnd))
        time.sleep(.18)
    def guard():
        if (user.GetForegroundWindow() != hwnd or not current() or
                any(user.GetAsyncKeyState(v) & 0x8000 for v in (16, 17, 18, 91, 92))):
            raise OSError("The active window or input state changed.")
    guard()
    return guard


def type_text(api, hwnd, node, current, value, *, append=False, enter=False):
    if not current():
        raise OSError("The approved document changed.")
    api.check(node.method(3, api._HRESULT)(node.ptr))
    guard = foreground(hwnd, current)
    # SetFocus may return before Edge exposes keyboard focus through UI Automation.
    for _ in range(8):
        guard()
        if node.property(30008) or node.property(api._IS_PASSWORD):
            break
        time.sleep(.06)
    def focused():
        guard()
        if not node.property(30008) or node.property(api._IS_PASSWORD):
            raise OSError("The approved field lost focus.")
    focused()
    if append:
        send([key(17), key(35), key(35, True), key(17, True)])
        for index, line in enumerate(value.split("\n")):
            if index:
                focused()
                # A Unicode line feed is ignored by Chromium. Keep Enter confined to this editor.
                send([key(16), key(13), key(13, True), key(16, True)])
            for start in range(0, len(line), 64):
                focused()
                events = []
                encoded = line[start:start+64].encode("utf-16-le")
                for i in range(0, len(encoded), 2):
                    unit = int.from_bytes(encoded[i:i+2], "little")
                    events.extend([key(unit, unicode=True), key(unit, True, True)])
                send(events)
    if enter:
        focused()
        send([key(13), key(13, True)])


def pointer(api, automation, hwnd, node, current, action, point, end=None):
    if not current():
        raise OSError("The approved document changed.")
    # Ask the verified document to take focus. Windows can refuse. Never inject input on refusal.
    node.method(3, api._HRESULT)(node.ptr)
    guard = foreground(hwnd, current)
    user = c.windll.user32
    user.WindowFromPoint.restype = w.HWND
    user.GetAncestor.restype = w.HWND
    bounds = api._bounds(node)

    def move(x, y):
        guard()
        if (not bounds[0] <= x < bounds[2] or not bounds[1] <= y < bounds[3]
                or api._bounds(node) != bounds or user.GetAncestor(w.HWND(user.WindowFromPoint(w.POINT(x,y))), 2) != hwnd):
            raise OSError("The point no longer belongs to the approved Edge control.")
        with ExitStack() as stack:
            hit = stack.enter_context(automation.interface(7, (w.POINT,), (w.POINT(x,y),)))
            walker = stack.enter_context(automation.interface(api.Automation.CONTROL_WALKER))
            for _ in range(24):
                if not hit or hit.property(api._IS_PASSWORD):
                    raise OSError("The target is obstructed.")
                if api._same(automation, node, hit):
                    break
                if hit.property(api._CONTROL_TYPE) in {api._BUTTON, api._EDIT, api._COMBO, api._LINK, api._DOCUMENT}:
                    raise OSError("A different control covers the target.")
                hit = stack.enter_context(walker.interface(api.TreeWalker.PARENT, (api._POINTER,), (hit.ptr,)))
            else:
                raise OSError("The point could not be verified.")
        if not user.SetCursorPos(x, y):
            raise OSError("Windows blocked pointer input.")

    pos = w.POINT()
    if user.GetAsyncKeyState(1) & 0x8000:
        raise OSError("The operator is using the mouse.")
    move(*point)
    if action == "hover":
        return
    time.sleep(.12)
    guard()
    if not user.GetCursorPos(c.byref(pos)) or (pos.x, pos.y) != tuple(point):
        raise OSError("The operator moved the pointer.")
    move(*point)
    if action == "point":
        send([mouse(2), mouse(4)])
    elif action == "drag" and end:
        send([mouse(2)])
        try:
            for step in range(1, 13):
                move(*(round(a + (b-a)*step/12) for a,b in zip(point,end)))
        finally:
            send([mouse(4)])
