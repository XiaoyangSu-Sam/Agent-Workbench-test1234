"""Read one approved document in a regular Edge work profile through Windows accessibility."""
import asyncio
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from contextlib import suppress
from hashlib import sha256
from urllib.parse import urlsplit

from .browser_atlassian import check_barrier, has_jira_fields, is_confluence, jira_key
from .browser_targets import SIGN_IN_FAILURE, is_short_link
from .confluence_reader import accessible_article, clean_visible_text
from .errors import HarnessError
from .operational_browser import LOGIN_ROUTE, OperationalBrowser, _blocked, _shown_url, _stopped
from .runtime.processes import child_environment
from .edge_controls import portal


def elevated(pid):
    """Query TokenElevation with read-only handles. Treat denied access as unknown."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.PHANDLE]
    security.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                             wintypes.DWORD, wintypes.LPDWORD]
    process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return None
    token = wintypes.HANDLE()
    try:
        if not security.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        flag, size = wintypes.DWORD(), wintypes.DWORD()
        if not security.GetTokenInformation(token, 20, ctypes.byref(flag), ctypes.sizeof(flag), ctypes.byref(size)):
            return None
        return bool(flag.value)
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)


def edge_window_args(executable, url, profile, *, tab=False):
    args = [str(executable)]
    if not tab:
        args.append("--new-window")
    if profile:
        args.append(f"--profile-directory={profile}")
    return [*args, url]


def find_edge():
    import winreg

    app_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with suppress(OSError):
            with winreg.OpenKey(hive, app_path) as key:
                path = Path(winreg.QueryValueEx(key, None)[0].strip('"'))
                if path.is_absolute() and path.is_file():
                    return path
    for variable in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData"):
        if root := os.environ.get(variable):
            path = Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            if path.is_file():
                return path
    raise _blocked("Windows could not find Microsoft Edge. Open the work profile in Edge and try the requested link again.")


def window_process(hwnd):
    get_pid = ctypes.windll.user32.GetWindowThreadProcessId
    get_pid.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    pid = wintypes.DWORD()
    get_pid(hwnd, ctypes.byref(pid))
    return pid.value


def preferred_window(windows):
    """Consider only the foreground Edge window or a single unambiguous Edge window."""
    if len(windows) == 1:
        return next(iter(windows))
    foreground = ctypes.windll.user32.GetForegroundWindow
    foreground.restype = wintypes.HWND
    hwnd = foreground()
    return next((window for window in windows if window[0] == hwnd), None)


def _approving_window(windows, marker):
    """Match only a transient workbench marker. Never retain or report other window captions."""
    if not re.fullmatch(r"[0-9a-f]{12}", marker):
        return None
    title = f"Agent Lab [{marker}]"
    get_title = ctypes.windll.user32.GetWindowTextW
    get_title.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    prefix = ctypes.create_unicode_buffer(len(title) + 1)
    matches = [pair for pair in windows
               if get_title(pair[0], prefix, len(prefix)) == len(title) and prefix.value == title]
    return matches[0] if len(matches) == 1 else None


def _new_tab_proof(before, after):
    """Only one new, selected native tab in the same window can qualify for cleanup."""
    prior = before.get("ids", [])
    ids = after.get("ids", [])
    active = after.get("active")
    if (not prior or before.get("active") not in prior or not active or not after.get("document")
            or not after.get("address") or len(set(prior)) != len(prior) or len(ids) != len(prior) + 1
            or active in prior or set(ids) != set(prior) | {active}):
        return None
    return {"prior": prior, "active": active, "document": after["document"], "address": after["address"]}


def edge_windows(executable):
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    expected = os.path.normcase(str(Path(executable).resolve()))
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    windows = set()

    @callback
    def visit(hwnd, _):
        name = ctypes.create_unicode_buffer(64)
        if not user.IsWindowVisible(hwnd) or not user.GetClassNameW(hwnd, name, len(name)) or name.value != "Chrome_WidgetWin_1":
            return True
        pid = window_process(hwnd)
        process = kernel.OpenProcess(0x1000, False, pid)
        if process:
            try:
                path = ctypes.create_unicode_buffer(4096)
                length = wintypes.DWORD(len(path))
                if kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(length)):
                    if os.path.normcase(path.value) == expected:
                        windows.add((hwnd, pid))
            finally:
                kernel.CloseHandle(process)
        return True

    user.EnumWindows(visit, 0)
    return windows


_LABELS = {"description", "issue description", "描述", "工单描述", "status", "状态",
           "assignee", "reporter", "priority", "components", "labels", "activity", "comments"}
_EMPTY = re.compile(r"^(?:no description(?: (?:has been )?(?:provided|added))?|add (?:a )?description"
                    r"|click to add(?: a)? description|暂无描述|没有描述|添加描述)(?:[.!。…]+)?$", re.I)


def _visual_source(view):
    # OCR may scroll and add estimates that differ between reads. Bind the visible article
    # title, non-image rows and links to the original observation while approval is pending.
    rows = [r for r in view.get("rows", ()) if r["kind"] not in {"image", "ocr"}]
    source = [view.get("title"), rows, view.get("links", [])]
    return sha256(json.dumps(source, ensure_ascii=True).encode("ascii")).digest()


def work_edge_evidence(view, heading, cursor=0):
    rows = view.get("rows") or []
    headings = [(index, row) for index, row in enumerate(rows) if row["kind"] == "heading"]
    title = (headings[0][1]["name"] if headings else view.get("title", ""))[:300]
    view_title = view.get("title", "")
    alert = next((row["name"] for row in rows if row["kind"] == "alert"), "")
    detail = next((row["name"] for row in rows if row["kind"] == "text"), "")[:400]
    result = {"url": _shown_url(view["url"]), "title": title or view_title, "alert": alert[:400], "detail": detail}
    key = jira_key(result["url"])
    if key and title and any(row["name"].strip().upper() == key for row in rows):
        issue = result["jira_issue"] = {"key": key, "title": title}
        for index, row in enumerate(rows):
            label, _, value = row["name"].partition(":")
            label = label.strip().casefold()
            if label in {"status", "状态"}:
                following = rows[index + 1]["name"] if index + 1 < len(rows) and rows[index + 1]["kind"] in {
                    "text", "button"
                } else ""
                if status := (value.strip() or following):
                    issue["status"] = status[:160]
            if label in {"description", "issue description", "描述", "工单描述"} and "description_state" not in issue:
                parts = [value.strip()] if value.strip() else []
                for following in rows[index + 1:]:
                    name = following["name"]
                    if following["kind"] in {"heading", "alert"} or name.strip(": ").casefold() in _LABELS:
                        break
                    if following["kind"] in {"text", "link"} or _EMPTY.fullmatch(name):
                        parts.append(name)
                description = " ".join(parts).strip()
                if description:
                    if _EMPTY.fullmatch(description):
                        issue["description_state"] = "empty"
                    else:
                        issue.update(description_state="present", description=description[:1600])
                        if len(description) > 1600:
                            issue["description_truncated"] = True

    if heading:
        parents, sections = [], []
        for index, row in headings:
            level = row.get("level") or 2
            while parents and parents[-1][0] >= level:
                parents.pop()
            parents.append((level, row["name"]))
            sections.append((index, level, row["name"], " > ".join(name for _, name in parents)))
        query = heading.casefold()
        matches = [item for item in sections if item[2].casefold() == query or
                   (" > " + item[3].casefold()).endswith(" > " + query)]
        result["section_matches"] = len(matches)
        if len(matches) == 1:
            start, level, name, path = matches[0]
            end = next((index for index, depth, _, _ in sections if index > start and depth <= level), len(rows))
            if passage := " ".join(row["name"] for row in rows[start + 1:end]
                                   if row["kind"] in {"text", "link", "list_item", "table_row", "ocr"}):
                result["section"] = {"title": clean_visible_text(title), "heading": clean_visible_text(name),
                                     "path": clean_visible_text(path), "passage": clean_visible_text(passage)[:1200]}
        else:
            result["heading_choices"] = [clean_visible_text(item[3])[:240] for item in (matches or sections)[:8]]
    check_barrier(result)
    if not heading and (view.get("exact_document") or is_confluence(view["url"])):
        if evidence := accessible_article(view, cursor):
            result.update(evidence)
        else:
            result["gaps"] = [*view.get("gaps", []), "No article body was verified. A title alone is insufficient."]
    return result


class WorkEdgeBrowser(OperationalBrowser):
    observe_only = True
    work_controls = True

    def __init__(self, session_id, workspace, url, profile="", image_ocr=False, *, document=False):
        super().__init__(session_id, workspace, url)
        self.profile, self.executable = profile, find_edge()
        self.window = None
        self.visible_url = url
        from .browser_semantics import exact_document
        if document and not exact_document(url):
            raise _blocked("Expected an exact work document address.")
        self.exact_document = document
        self.article = document or is_confluence(url)
        self.use_tab = self.article or (not jira_key(url) and portal(url))
        self.short_link = is_short_link(url)
        self.confirmation_url = ""
        self.preexisting = set()
        self.image_ocr = image_ocr and self.article
        self.visual_source = None
        self.attachment = ""
        self.workbench_tab = None
        self._tab_pair = None
        self._tab_before = self._task_tab = None
        self.control_epoch = 0
        self.submission_pending = False

    @property
    def target_url(self):
        return self.visible_url

    def status(self):
        state = "closed" if self.closed or (self.window and window_process(self.window[0]) != self.window[1]) else (
            "opening" if (not self.window and not self.manual_reason) or (self.startup and not self.startup.done()) else
            "manual" if self.manual else "agent")
        result = {"state": state, "url": _shown_url(self.visible_url), "read_only": True, "work_edge": True}
        if state == "agent" and getattr(self, "work_mode", None):
            result.update(read_only=self.work_mode == "read_only", interaction=self.work_mode)
        if self.attachment:
            result["attachment"] = self.attachment
        if state == "manual" and self.manual_reason:
            result.update(reason=self.manual_reason, sign_in_ready=self.sign_in_ready)
        return result

    async def _launch_link(self):
        """Hand one link to the work profile. Offline checks supply their own tab opener."""
        if sys.platform == "win32":
            # A process launch can be routed by Edge to any profile. Keep this path conservative.
            server = os.getpid()
            for pid in [server, *{p for _, p in edge_windows(self.executable)}]:
                state = elevated(pid)
                if state is not False:
                    who = "The Agent Lab server" if pid == server else "A visible Edge process"
                    why = "is elevated" if state else "has an unreadable privilege state"
                    raise _blocked(f"{who} {why}. External launches require normal privileges. "
                                   "Approve the link in a normal Edge workbench tab or select the approved page.")
        try:
            subprocess.Popen(edge_window_args(self.executable, self.entry_url, self.profile, tab=self.use_tab),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env=child_environment())
        except OSError as exc:
            raise _blocked("Windows could not open the page in your regular Edge profile.") from exc

    async def _new_window(self):
        self._tab_before = self._task_tab = None
        previous = self.preexisting = edge_windows(self.executable)
        reservation, self.workbench_tab = self.workbench_tab, None
        if reservation is not None and not self.profile:
            reply, marker = reservation
            # The approving browser creates the tab itself. Never start Edge from this path,
            # even if the click expires, a popup is blocked, or the user changes windows.
            self.use_tab = True
            self.attachment = "workbench_tab"
            self.window = _approving_window(previous, marker)
            # Edge may publish the changed caption slightly after the approval reaches the server.
            for _ in range(5):
                if self.window or reply.done() or self.closed:
                    break
                await asyncio.sleep(.05)
                self.window = _approving_window(previous, marker)
            state = elevated(self.window[1]) if self.window else None
            if state is not False:
                reason = ("The approving Edge window could not be identified." if not self.window else
                          "The approving Edge window is elevated." if state else
                          "Windows could not verify the approving Edge process privileges.")
                self.window = None
                self.manual_reason = (reason + " Select the approved page in a normal Edge window, "
                                      "then select Return to Agent.")
                return
            view = await self._probe(tabs=True)
            if view.get("target") and not self.short_link:
                self.attachment = "existing_tab"
                return
            if reply.done() or self.closed or self.window != _approving_window(edge_windows(self.executable), marker):
                self.manual_reason = ("The approval expired or the active Edge window changed. "
                                      "Select the approved page, then select Return to Agent.")
                return
            if view.get("tabs", {}).get("workbench") and not view.get("sign_in"):
                self._tab_before = (self.window, view["tabs"])
            reply.set_result(self.entry_url)
            return
        if self.use_tab and not self.profile and not self.short_link:
            self.window = preferred_window(previous)
            if self.window:
                # Only opaque native identities. Never collect other tabs' titles or addresses.
                view = await self._probe(tabs=True)
                if view.get("target"):
                    self.attachment = "existing_tab"
                    return
                if view.get("tabs") and not view.get("sign_in"):
                    self._tab_before = (self.window, view["tabs"])
                self.window = None
        await self._launch_link()
        deadline = asyncio.get_running_loop().time() + 9
        while asyncio.get_running_loop().time() < deadline and not self.closed:
            current = edge_windows(self.executable)
            opened = current - previous
            if self.use_tab:
                # Normal Edge decides which profile/window handles an external link. It may reuse a window.
                self.window = next(iter(opened)) if len(opened) == 1 else preferred_window(current)
                if self.window:
                    self.attachment = "profile_link"
                    return
                await asyncio.sleep(.15)
                continue
            if len(opened) == 1:
                self.window = opened.pop()
                return
            if len(opened) > 1:
                break
            await asyncio.sleep(.15)
        if self.closed:
            raise _stopped()
        if not self.use_tab:
            raise _blocked("Agent Lab could not identify its new Edge window. Open the requested page again.")

    async def return_for_review(self):
        async with self.operation:
            if (not self._tab_pair or self.attachment != "workbench_tab" or self.closed or self.manual
                    or self.pausing or self.visible_url != self.entry_landing_url):
                return False
            try:
                return bool((await self._probe(review=True)).get("review"))
            except (OSError, HarnessError):
                # Attention is optional. The pending approval and its validation are mandatory.
                return False

    async def _probe(self, *, read=False, vision=False, vision_status=False, plan=None, interaction=None,
                     tabs=False, close_tab=None, review=False):
        if self.use_tab and not self.window and not self.closed:
            return {}
        if not self.window or self.closed or window_process(self.window[0]) != self.window[1]:
            raise _stopped()
        hwnd, pid = self.window
        if self.attachment == "workbench_tab" and elevated(pid) is not False:
            raise _blocked("Windows could not verify normal privileges for the selected Edge process.")
        script = Path(__file__).with_name("work_edge_uia.py")
        mode = "vision" if vision else (("ocr" if self.image_ocr else "read") if read else "status")
        if vision_status:
            mode = "vision_status"
        if tabs:
            mode = "tabs"
        payload = None
        if close_tab or plan or interaction:
            mode = "close_tab" if close_tab else ("vision_batch" if plan else "interaction")
            payload = json.dumps(close_tab or plan or interaction, ensure_ascii=True, allow_nan=False).encode("ascii")
        if review:
            mode = "review"
        if self._tab_pair and not self.manual and (interaction or vision or vision_status or plan or read or review):
            payload = json.dumps({"pair": self._tab_pair, "value": plan or interaction}, allow_nan=False).encode("ascii")
            mode = "paired_" + mode
        expected = self.entry_landing_url or self.entry_url
        if (read or vision) and self.short_link and not self.entry_landing_url:
            raise _blocked("Confirm the resolved Confluence page before reading.")
        if self.exact_document:
            mode = "document_" + mode
        command = [sys.executable, "-I", "-B", str(script), str(hwnd), str(pid), _shown_url(expected), mode]
        try:
            process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE if payload else subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=child_environment(),
                creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
            raise _blocked("The work Edge window opened. Windows could not start its accessibility reader.") from exc
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(payload) if payload else process.communicate(),
                                               6 if close_tab or review else (55 if mode.removeprefix("document_").removeprefix("paired_")
                                                                   in {"ocr", "vision", "vision_batch"} else 25))
        except (TimeoutError, asyncio.CancelledError) as exc:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise _blocked("The work Edge window opened. Windows accessibility did not respond.") from exc
        try:
            data = json.loads(stdout)
            if process.returncode or not isinstance(data, dict):
                raise ValueError()
        except ValueError as exc:
            raise _blocked("The work Edge window opened. Windows could not read the approved page through accessibility.") from exc
        if data.get("closed"):
            raise _stopped()
        if self.closed:
            raise _stopped()
        if (url := data.get("url", "")).startswith(("https://", "http://")):
            self.visible_url = _shown_url(url)
        return data

    def _login_reason(self, view):
        if view.get("sign_in_failed"):
            return "Edge reported a sign-in failure. Verify the work profile and open the article, then select Return to Agent."
        if view.get("other_site") or view.get("sign_in"):
            return "Complete any sign-in in Edge and select the approved tab, then select Return to Agent."
        if view.get("other_site") is False:
            return "Select the requested article or ticket in Edge, then select Return to Agent."
        if not self.window:
            return "Bring the requested work Edge tab to the foreground, then select Return to Agent."
        if not view.get("url"):
            return "Wait for the requested page in your work Edge window, then select Return to Agent."
        if (not self.same_origin(view["url"])
                or (not view.get("target") and LOGIN_ROUTE.search(urlsplit(view["url"]).path))):
            return "Complete any sign-in in the work Edge window, then select Return to Agent."
        return ""

    async def _wait_for_page(self):
        deadline = asyncio.get_running_loop().time() + 8
        while True:
            if self.use_tab and self.attachment == "profile_link":
                # Edge may activate a different profile's window after the launch request.
                windows = edge_windows(self.executable)
                opened = windows - self.preexisting
                self.window = next(iter(opened)) if len(opened) == 1 else preferred_window(windows) or self.window
            view = await self._probe(tabs=True) if self._tab_before else await self._probe()
            if view.get("sign_in"):
                self._tab_before = None
            if view.get("target") and not view.get("sign_in"):
                return view
            if asyncio.get_running_loop().time() >= deadline:
                return view
            await asyncio.sleep(.2)

    async def open(self, *, for_agent=False):
        await self._new_window()
        if self.attachment == "workbench_tab" and self.manual_reason:
            self.manual = True
            return
        view = await self._wait_for_page() if (for_agent or self.article) and self.window else await self._probe()
        confirm_profile = self.use_tab and self.profile and self.window in self.preexisting
        self.manual = bool(not for_agent or not view.get("target") or self._login_reason(view)
                           or self.short_link or confirm_profile)
        self.manual_reason = self._login_reason(view) or (
            "Open the approved item in your work Edge window, then select Return to Agent." if self.manual else "")
        if (self.attachment == "workbench_tab" and self.manual and self._tab_before
                and view.get("tabs", {}).get("workbench") == self._tab_before[1].get("workbench")):
            self.manual_reason = ("The approved tab did not become active. Check whether Edge blocked the new tab. "
                                  "Select the approved page, then select Return to Agent.")
        if view.get("target") and self.short_link:
            self.confirmation_url = self.visible_url
            self.manual_reason = "Confirm that the short link opened the intended article, then select Return to Agent."
        elif view.get("target") and confirm_profile:
            self.manual_reason = "Confirm the intended Edge profile and article, then select Return to Agent."
        if not self.manual:
            self.entry_landing_url = self.visible_url
            if (self.attachment in {"profile_link", "workbench_tab"} and self._tab_before and self.window == self._tab_before[0]
                    and self.visible_url == _shown_url(self.entry_url)):
                proof = _new_tab_proof(self._tab_before[1], view.get("tabs", {}))
                if proof:
                    self._task_tab = (self.window, proof)
                    before = self._tab_before[1]
                    if self.attachment == "workbench_tab" and before.get("workbench"):
                        self._tab_pair = {"source": before["active"], "task": proof["active"],
                                          "workbench": before["workbench"]}
            self.control_changed.set()
        self._tab_before = None

    async def page_blocker(self):
        if self.use_tab and self.manual:
            candidate = preferred_window(edge_windows(self.executable))
            if candidate and candidate != self.window:
                previous = self.window
                self.window = candidate
                try:
                    view = await self._probe()
                except BaseException:
                    self.window = previous
                    raise
                if view.get("target"):
                    return self._login_reason(view)
                self.window = previous
        return self._login_reason(await self._probe())

    async def takeover(self):
        self._tab_pair = None
        self._task_tab = None
        self.control_epoch += 1
        self.pausing = True
        async with self.operation:
            self.manual, self.manual_reason = True, ""
            self.pausing = False
            self.control_changed.clear()
        return self.status()

    async def resume(self):
        self._tab_pair = None
        self._task_tab = None
        async with self.operation:
            if self.use_tab and not self.window:
                self.window = preferred_window(edge_windows(self.executable))
            view = await self._probe()
            self.manual_reason = self._login_reason(view)
            if (self.short_link and not self.entry_landing_url and view.get("target")
                    and self.confirmation_url != self.visible_url):
                self.confirmation_url = self.visible_url
                self.manual_reason = "Confirm the resolved Confluence article, then select Return to Agent."
            if (not self.use_tab and not view.get("target") and view.get("other_site") is False
                    and not view.get("sign_in")):
                # Sign-in sometimes ends on the site home page. Use the same normal profile to reopen the exact item.
                await self._new_window()
                view = await self._wait_for_page()
                self.manual_reason = self._login_reason(view)
            if not view.get("target") and not self.manual_reason:
                self.manual_reason = "Open the requested item in your work Edge window, then select Return to Agent."
            if self.manual_reason:
                self.manual = True
                raise _blocked(self.manual_reason)
            self.manual = False
            self.entry_landing_url = self.visible_url
            self.control_changed.set()
        return self.status()

    async def reopen(self):
        return self.status()

    def _pause_for_target(self, view, reason):
        self.control_epoch += 1
        self.manual = True
        self.manual_reason = reason or "Select the approved tab and return control."
        self.control_changed.clear()
        if view.get("other_site") is False and not (view.get("sign_in") or view.get("sign_in_failed")):
            raise HarnessError("browser_target_lost",
                "Edge left the approved item or tab. Agent Lab stopped. Select the requested article or ticket "
                "in Edge and verify the page before starting another request.", "browser")
        raise _blocked(self.manual_reason)

    async def observe(self, heading=None, jira_fields=(), cursor=0):
        async with self.operation:
            if self.manual:
                raise _blocked("Return control of the work Edge window before reading.")
            deadline = asyncio.get_running_loop().time() + (10 if self.article else 4)
            previous = None
            while True:
                view = await self._probe(read=True)
                reason = self._login_reason(view)
                if self.article and not reason and any(
                        row["kind"] in {"heading", "alert"} and SIGN_IN_FAILURE.match(row["name"])
                        for row in view.get("rows", ())[:2]):
                    reason = self._login_reason({"sign_in_failed": True})
                if reason or not view.get("target"):
                    self._pause_for_target(view, reason)
                result = work_edge_evidence(view, heading, cursor)
                if self.article and not heading and not cursor:
                    self.visual_source = _visual_source(view)
                if page := result.get("confluence_page"):
                    evidence = page.get("title"), page["revision"], tuple(sorted(page["gaps"]))
                    stable = previous == evidence and "The article was still loading." not in page["gaps"]
                    if stable or cursor:
                        return self.check_article(result, cursor)
                    previous = evidence
                    if asyncio.get_running_loop().time() >= deadline:
                        page["partial"] = True
                        page["gaps"].append("The article could not be verified as stable.")
                        return self.check_article(result, cursor)
                if (has_jira_fields(result.get("jira_issue"), jira_fields) or result.get("section")
                        or asyncio.get_running_loop().time() >= deadline):
                    return result
                await asyncio.sleep(.2)

    async def _vision_view(self, url, *, capture=False, plan=None):
        async with self.operation:
            if (not self.article or not url or self.entry_landing_url != url or self.visible_url != url
                    or self.status()["state"] != "agent"):
                raise _blocked("The approved Edge article is no longer selected.")
            view = await self._probe(vision=capture, vision_status=not capture, plan=plan)
            if (not view.get("target") or self._login_reason(view) or self.visible_url != url
                    or self.status()["state"] != "agent"):
                raise _blocked("Edge could not verify the selected article during the image read.")
            if capture and self.visual_source != _visual_source(view):
                raise _blocked("The article changed while waiting for image approval.")
            return view

    async def verify_vision(self, url):
        await self._vision_view(url)

    async def capture_vision(self):
        view = await self._vision_view(self.entry_landing_url, capture=True)
        return {key: view.get(key, []) for key in ("vision_tiles", "vision_gaps")}

    async def capture_vision_batch(self, plan):
        view = await self._vision_view(self.entry_landing_url, capture=True, plan=plan)
        return {k: view[k] for k in ("vision_tiles", "vision_gaps", "vision_progress") if k in view}

    async def work_control(self, payload):
        async with self.operation:
            if self.closed or self.manual or self.pausing or not self.entry_landing_url:
                raise _blocked("Return to Agent on the approved tab before interacting.")
            if payload.get("action") not in {"inspect", "visual_capture"}:
                # Leave interactive pages, drafts and uncertain submissions for operator review.
                self._task_tab = None
            if payload.get("action") == "submit":
                if self.submission_pending:
                    raise _blocked("Check the previous submission manually before starting another task.")
                self.submission_pending = True
            view = await self._probe(interaction=payload)
            if not view.get("target") or self._login_reason(view) or not self.same_origin(self.visible_url):
                self._pause_for_target(view, self._login_reason(view))
            if view.get("blocked"):
                if view.get("input_sent") is False:
                    if payload["action"] == "submit":
                        self.submission_pending = False
                    raise HarnessError("browser_input_refused", view["blocked"], "browser", input_sent=False)
                raise _blocked(view["blocked"])
            if payload["action"] == "inspect" and payload.get("after") and self.entry_landing_url != self.visible_url:
                self.entry_landing_url = self.visible_url
                self.navigation += 1
                self.article = is_confluence(self.visible_url)
                self.article_revision = self.visual_source = None
            return view

    async def finish_task_tab(self):
        """One attempt at the verified native tab. A failed check leaves the window alone."""
        async with self.operation:
            owned, self._task_tab = self._task_tab, None
            if (not owned or self.closed or self.manual or self.pausing or self.control_epoch
                    or self.submission_pending or self.window != owned[0] or self.attachment not in {"profile_link", "workbench_tab"}
                    or self.entry_landing_url != self.visible_url or getattr(self, "text_checkpoint", None)
                    or getattr(self, "vision_checkpoint", None)):
                return False
            try:
                result = await self._probe(close_tab=owned[1])
                return bool(result.get("invoked"))
            except (HarnessError, OSError):
                return False

    async def close(self):
        self._tab_pair = None
        self._task_tab = self._tab_before = None
        self.control_epoch += 1
        self.closed = True
        self.control_changed.set()
        await self.stop_sign_in_watch()
        if self.startup and not self.startup.done() and self.startup is not asyncio.current_task():
            self.startup.cancel()
            await asyncio.gather(self.startup, return_exceptions=True)
