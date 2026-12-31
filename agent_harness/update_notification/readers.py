"""Read-only providers. Neither accepts a workspace, URL or command from an HTTP request."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from urllib.parse import quote, unquote, urlsplit

from . import Result, compare_pr, compare_zip, git_url


def _environment():
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "HOME", "USERPROFILE",
            "LOCALAPPDATA", "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "SYSTEMDRIVE",
            "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "LANG", "LC_ALL", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"}
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def git_check(window, root, state_dir, product, origin, initial_pr=None):
    try:
        git_url(origin)
    except (ValueError, TypeError):
        return Result("git", "suppressed", reason="invalid_config")
    if not (root / ".git").exists():
        return Result("git", "suppressed", reason="not_repository")
    env = dict(_environment(), GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GCM_GUI_PROMPT="0",
               GIT_ASKPASS="", SSH_ASKPASS="", GIT_OPTIONAL_LOCKS="0")
    exe = shutil.which("git", path=env.get("PATH"))
    if not exe:
        return Result("git", "unavailable", reason="git_missing")

    def git(*args):
        return window.run([exe, "-c", "credential.interactive=false", "-c", "core.askPass=",
                           "-c", "http.followRedirects=false", "-c", "protocol.allow=never",
                           "-c", "protocol.https.allow=always", *args], cwd=root, env=env)

    with window.stage("git_root"):
        if Path(git("rev-parse", "--show-toplevel").strip()).resolve() != root:
            return Result("git", "suppressed", reason="not_repository")
    with window.stage("git_origin"):
        origins = git("remote", "get-url", "--all", "origin").splitlines()
        if origins != [origin]:
            suffix = len(origins) == 1 and origins[0].removesuffix(".git") == git_url(origin)
            return Result("git", "suppressed", reason="origin_suffix_mismatch" if suffix else "origin_mismatch")
    with window.stage("git_remote"):
        refs = git("ls-remote", "origin", "refs/pull/*/head")
    return compare_pr(refs, state_dir, product, origin, initial_pr, window=window)


def sharepoint_target(folder):
    """Require the original folder URL, never a sharing token or redirected library view."""
    if re.search(r"[\x00-\x20\\?#]", folder):
        raise ValueError("Invalid address")
    url = urlsplit(folder)
    if url.scheme != "https" or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.sharepoint\.com", url.netloc):
        raise ValueError("Invalid SharePoint host")
    parts = [unquote(p, errors="strict") for p in url.path.removesuffix("/").split("/")[1:]]
    if (len(parts) < 4 or parts[0] not in ("sites", "teams", "personal")
            or any(p in ("", ".", "..") or p != p.strip() or re.search(r"[\x00-\x1f/\\%?#:]", p) for p in parts)
            or parts[-1].lower().endswith((".zip", ".aspx"))):
        raise ValueError("Invalid folder path")
    host = "https://" + url.netloc
    site = host + quote("/" + "/".join(parts[:2]))
    path = "/" + "/".join(parts)
    view = site + "/" + quote(parts[2]) + "/Forms/AllItems.aspx?id=" + quote(path, safe="")
    literal = quote(path.replace("'", "''"))
    api = site + f"/_api/web/GetFolderByServerRelativePath(decodedUrl='{literal}')/Files?$select=Name&$top=500"
    return view, api


def _directory(window, path):
    if not path.is_absolute():
        raise ValueError("Expected an absolute directory")
    with os.scandir(path) as files:
        for index, entry in enumerate(files):
            window.require_time()
            if index >= 5000:
                raise ValueError("Incomplete directory")
            if entry.name.lower().endswith(".zip") and entry.is_file(follow_symlinks=False):
                yield entry.name


def zip_check(window, state_dir, product, installed, edition, *, prefix, directory=None,
              folder=None, webview2_sdk=None):
    if bool(directory) == bool(folder):
        return Result("zip", "suppressed", reason="invalid_config")
    if directory:
        with window.stage("zip_listing"):
            return compare_zip(_directory(window, Path(directory)), prefix, installed, edition)
    try:
        view, api = sharepoint_target(folder)
    except (ValueError, TypeError):
        return Result("zip", "suppressed", reason="folder_required")
    required = ("Microsoft.Web.WebView2.Core.dll", "WebView2Loader.dll")
    if (os.name != "nt" or not webview2_sdk or not Path(webview2_sdk).is_absolute()
            or not all((Path(webview2_sdk) / name).is_file() for name in required)):
        return Result("zip", "unavailable", reason="sdk_required")
    key = hashlib.sha256(json.dumps([product, "zip", view]).encode()).hexdigest()
    payload = {"page": view, "api": api, "sdk": webview2_sdk, "profile": str(state_dir / key)}
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).with_name("sharepoint.ps1")
    with window.stage("zip_listing"):
        raw = window.run([str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-File", str(script)],
                         data=json.dumps(payload).encode("ascii"), env=_environment())
    listing = json.loads(raw)
    if listing.get("complete") is not True or not isinstance(listing.get("names"), list):
        return Result("zip", "partial")
    return compare_zip(listing["names"], prefix, installed, edition, view)
