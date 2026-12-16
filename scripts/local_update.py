"""Install reviewed local builds without modifying the receiving program or personal state."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
from uuid import uuid4

HERE = Path(__file__).resolve()
HOME = HERE.parents[1]
INDEX = "SOURCE-MANIFEST.json"
PACKAGE = "AGENT-LAB-UPDATE.json"
STATE = Path(".harness/local-update")
SELECT = STATE / "active.json"
STABLE = {"Start.bat", "Stop.bat", "Update.bat", "scripts/local_update.py",
          "scripts/windows_launcher.py", "scripts/windows_launch.cmd", "agent_harness/__main__.py"}
REQUIRED = STABLE | {"agent_harness/server.py", "agent_harness/__init__.py", "agent_harness/static/index.html",
                     "agent_harness/store.py", "pyproject.toml"}
ROOT_FILES = {"AGENTS.md", "README.md", "README_AGENT.md", "CHANGELOG.md", "SECURITY.md",
              "COPILOT_SETUP.md", ".gitignore", ".gitattributes", ".python-version", "pyproject.toml",
              "uv.lock", "Start.bat", "Stop.bat", "Update.bat", "skills/local-coding/SKILL.md"}
FORMAT = "agent-lab-local-1"
DATA = "agent-lab-0137-compatible"


class Hold(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def unique(pairs):
    result = {}
    for name, value in pairs:
        require(name not in result, "Duplicate JSON key.")
        result[name] = value
    return result


def local(path, *, ancestors=True):
    path = Path(os.path.abspath(path))
    for item in (path, *path.parents) if ancestors else (path,):
        try:
            stat = item.lstat()
        except FileNotFoundError:
            continue
        require(not item.is_symlink() and not getattr(stat, "st_file_attributes", 0) & 0x400,
                "Linked paths and junctions are not allowed.")
    return path


def separate(first, second):
    first, second = local(first), local(second)
    require(not first.is_relative_to(second) and not second.is_relative_to(first),
            "Choose a separate folder outside the installation.")


def check_name(name):
    path = PurePosixPath(name)
    require(name and name == path.as_posix() and not path.is_absolute() and not re.search(r'[\\:<>"|?*\x00-\x1f]', name)
            and all(p not in {"..", "."} and p == p.rstrip(" .") and not PureWindowsPath(p).is_reserved()
                    for p in path.parts), "Invalid Windows program path.")
    ok = (name in ROOT_FILES or
          (len(path.parts) == 2 and path.parts[0] == "config" and name.endswith(".yaml.example")) or
          (len(path.parts) >= 2 and path.parts[0] in {"agent_harness", "docs", "scripts", "web"}
           and not any(p.startswith(".") or p.lower() in {"__pycache__", "node_modules", "private", "chat",
                                                            "uploads", "workspace", "credentials"} for p in path.parts)))
    require(ok and path.suffix.lower() not in {".sqlite", ".sqlite3", ".db", ".log", ".pem", ".key", ".pfx", ".p12"}
            and path.name.lower() not in {"model.yaml", "execution.yaml", "environment.yaml", "secrets.json"},
            "Path outside the reviewed program inventory.")


def validate(names):
    seen = set()
    for name in names:
        check_name(name)
        require(name.casefold() not in seen, "Duplicate Windows program path.")
        seen.add(name.casefold())
    require(REQUIRED <= set(names), "Incomplete program inventory. Integrate the updater and baseline first.")


def read_json(path):
    require(local(path).is_file(), "Missing " + path.name + ". Select the inner reviewed folder.")
    obj = json.loads(path.read_bytes(), object_pairs_hook=unique)
    require(isinstance(obj, dict), "Expected a JSON object.")
    return obj


def file_bytes(folder, name):
    path = local(folder / name)
    require(path.is_file() and path.stat().st_nlink == 1, "Missing or linked program file: " + name)
    return path.read_bytes()


def inventory(folder):
    entries = read_json(folder / INDEX)
    entries.pop("workspace/README.md", None)
    validate(entries)
    require(all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in entries.values()),
            "Unknown baseline. Reconcile the program inventory first.")
    return entries


def fingerprint(entries):
    return digest(encode(entries))


def inspect(folder, names):
    validate(names)
    result = {}
    for name in sorted(names):
        raw = file_bytes(folder, name)
        result[name] = {"size": len(raw), "sha256": digest(raw)}
    return result


def hashes(files):
    return {name: entry["sha256"] for name, entry in files.items()}


def build_path(root, folder):
    # Keep nested resources within the Windows path budget. Earlier local previews used 32 hex digits.
    if re.fullmatch("[0-9a-f]{16}", folder):
        return local(root / ".harness" / "b" / folder)
    require(re.fullmatch("[0-9a-f]{32}", folder), "Invalid selection. Use recovery.")
    return local(root / STATE / "builds" / folder)


def read_build(root, entry, verify=False):
    if entry["folder"] == ".":
        path = root
    else:
        path = build_path(root, entry["folder"])
    expected = inventory(path)
    require(fingerprint(expected) == entry["id"], "Selected build inventory changed.")
    if verify:
        require(hashes(inspect(path, expected)) == expected, "Selected build is incomplete or modified.")
    return path, expected


def selection(root):
    pointer = local(root / SELECT)
    if not pointer.exists():
        return {"active": {"folder": ".", "id": fingerprint(inventory(root))}}
    return read_json(pointer)


def active_source(root):
    if not (root / SELECT).exists():
        return root
    return read_build(root, selection(root)["active"], verify=True)[0]


def copy_program(origin, target, entries):
    target.mkdir(parents=True, exist_ok=False)
    for name, expected in sorted(entries.items()):
        raw = file_bytes(origin, name)
        require(digest(raw) == expected, "Changed during copy: " + name)
        path = local(target / name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)
    require(hashes(inspect(target, entries)) == entries, "Prepared bytes changed during verification.")


def develop(root, target):
    separate(root, target)
    source, base = read_build(root, selection(root)["active"])
    copy_program(source, target, hashes(inspect(source, base)))
    (target / INDEX).write_bytes(encode(base))
    return fingerprint(base)


def proposal(root, include=()):
    require(not (root / SELECT).exists(), "Prepare a separate working copy of the active build first.")
    base = inventory(root)
    files = inspect(root, set(base) | set(include))
    return {"format": FORMAT, "data": DATA, "base": fingerprint(base), "build": fingerprint(hashes(files)),
            "files": files}


def export(root, target, approved):
    separate(root, target)
    require(approved == proposal(root, approved["files"]), "The tested revision changed. Review and test again.")
    copy_program(root, target, hashes(approved["files"]))
    (target / PACKAGE).write_bytes(encode(approved))
    require(payload(target) == approved, "Export verification failed.")


def payload(folder):
    manifest = read_json(folder / PACKAGE)
    require(set(manifest) == {"format","base","data","build","files"} and manifest["format"] == FORMAT
            and manifest["data"] == DATA and isinstance(manifest["files"], dict), "Unsupported program or data format.")
    files = manifest["files"]
    validate(files)
    allowed = set(files) | {PACKAGE}
    dirs = {str(p) for n in files for p in PurePosixPath(n).parents if str(p) != "."}
    seen = set()
    def fail(_):
        raise Hold("Incomplete update folder scan.")
    for base, nested, names in os.walk(folder, onerror=fail):
        for name in nested + names:
            item = local(Path(base) / name, ancestors=False)
            rel = item.relative_to(folder).as_posix()
            require(rel in (dirs if item.is_dir() else allowed), "Unexpected update file or folder.")
            if item.is_file():
                seen.add(rel)
    require(seen == allowed, "Missing update files.")
    actual = inspect(folder, files)
    require(actual == files and fingerprint(hashes(actual)) == manifest["build"], "Update integrity check failed.")
    return manifest


def dependencies(root):
    src = file_bytes(root, "pyproject.toml")
    project = tomllib.loads(src.decode())["project"]
    return project["requires-python"], project["dependencies"]


def preview(root, folder=None):
    current = selection(root)
    source, base = read_build(root, current["active"])
    if folder is not None:
        separate(root, folder)
        candidate = payload(folder)
        incoming = hashes(candidate["files"])
        require(candidate["build"] == current["active"]["id"] or candidate["base"] == current["active"]["id"],
                "Unsupported base. Prepare B again from the current active build.")
        origin = folder
    else:
        require("previous" in current, "No previous compatible build is recorded.")
        origin, incoming = read_build(root, current["previous"], verify=True)
    require(dependencies(origin) == dependencies(source), "Dependency contract changed. Verify the approved environment first.")
    require(not (set(base) - incoming.keys()) or folder is None, "Unexplained removal. Reconcile the inventory in B.")
    conflicts = []
    actual = hashes(inspect(source, base))
    for name in set(base) | incoming.keys():
        path = local(source / name)
        if name not in base and path.exists():
            actual[name] = digest(file_bytes(source, name))
        if actual.get(name) != base.get(name) and actual.get(name) != incoming.get(name):
            conflicts.append(name)
        if name in STABLE and incoming.get(name) != base.get(name):
            conflicts.append(name)
    if source == root:
        for top in ("agent_harness", "web", "scripts"):
            for current_dir, children, filenames in os.walk(source / top):
                children[:] = [d for d in children if d not in {"__pycache__", ".pytest_cache", "node_modules"}]
                for filename in filenames:
                    item = Path(current_dir) / filename
                    name = item.relative_to(source).as_posix()
                    if name not in base and name not in incoming and item.suffix.lower() in {
                            ".py", ".js", ".cjs", ".ts", ".tsx", ".css", ".html", ".cmd", ".ps1"}:
                        conflicts.append(name)
    require(not conflicts, "Local or bootstrap conflict. Reconcile in B: " + ", ".join(sorted(set(conflicts))))
    changed = sorted(n for n in set(base) | incoming.keys() if incoming.get(n) != base.get(n))
    if folder is not None and changed:
        size = sum(v["size"] for v in candidate["files"].values())
        require(shutil.disk_usage(root).free > size + 16_000_000, "Insufficient free space for an isolated build.")
    return {"from": current, "id": fingerprint(incoming), "entries": incoming, "changes": changed,
            "local": fingerprint(actual), "action": "install" if folder is not None else "rollback"}


def receipt(root, status, build, previous="", action="start"):
    target = local(root / STATE / "receipts")
    target.mkdir(parents=True, exist_ok=True)
    record = {"status": status, "build": build, "previous": previous, "action": action,
              "recovery": "Stop normally and choose the previous compatible build in Update.bat. Data is retained."}
    (target / (uuid4().hex + ".json")).write_bytes(encode(record))


@contextmanager
def exclusive(root):
    # Share both the control lock with Start/Stop and the SQLite service lock with direct CLI launches.
    if __package__:
        from .windows_launcher import lock
    else:
        from windows_launcher import lock
    state = local(root / ".harness")
    windows = local(state / "windows")
    windows.mkdir(parents=True, exist_ok=True)
    try:
        with lock(local(windows / "control.lock"), 0), lock(local(windows / "server.lock"), 0), \
                closing(sqlite3.connect(local(state / "service-lock.sqlite3"), timeout=0)) as db:
            db.execute("BEGIN EXCLUSIVE")
            yield
    except (sqlite3.OperationalError, TimeoutError) as exc:
        raise Hold("A service or another update is active. Stop normally and retry.") from exc


def preflight(root, source):
    state = Path(tempfile.mkdtemp(prefix="agent-lab-probe-"))
    env = {k:v for k,v in os.environ.items() if k.upper() in {
        "SYSTEMROOT","WINDIR","COMSPEC","TEMP","TMP","PATH","SYSTEMDRIVE","PATHEXT"}}
    env["AGENT_HARNESS_MODEL_PROVIDER"] = "fake"
    result = subprocess.run([sys.executable, "-I", "-B", str(HERE), "probe", str(source), str(state)],
                            env=env, cwd=state, capture_output=True, timeout=45, stdin=subprocess.DEVNULL)
    require(result.returncode == 0, "Isolated startup failed. Check the candidate imports and dependencies.")


def probe(source, state):
    sys.path.insert(0, str(source))
    sys.path.insert(1, str(HOME / "dependencies" / f"cp{sys.version_info.major}{sys.version_info.minor}"))
    from fastapi.testclient import TestClient
    from agent_harness.server import create_app
    app = create_app(state)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        info = client.get("/api/development/runtime", headers={"x-harness-token": app.state.token}).json()
        require(Path(info["source"]) == source and Path(info["root"]) == state and
                client.get("/health").json()["status"] == "ok" and client.get("/").status_code == 200,
                "Unexpected startup identity.")


def switch(root, folder, plan):
    if not plan["changes"]:
        return "unchanged"
    with exclusive(root):
        require(preview(root, folder) == plan, "Preview changed. Review again.")
        current, identity = plan["from"], plan["id"]
        previous = current["active"]
        if folder is None:
            entry = current["previous"]
            stage, _ = read_build(root, entry, verify=True)
        else:
            entry = {"id":identity, "folder":uuid4().hex[:16]}
            stage = build_path(root, entry["folder"])
            copy_program(folder, stage, plan["entries"])
            (stage / INDEX).write_bytes(encode(plan["entries"]))
        preflight(root, stage)
        receipt(root, "prepared", identity, previous["id"], plan["action"])
        require(preview(root, folder) == plan, "Candidate or destination changed during preparation.")
        read_build(root, entry, verify=True)
        pointer = local(root / SELECT)
        temp = pointer.with_name(uuid4().hex + ".pending")
        with temp.open("xb") as stream:
            stream.write(encode({"active":entry, "previous":previous}))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, pointer)
        receipt(root, "switched pending restart", identity, previous["id"], plan["action"])
        return "switched pending restart"


def choose():
    import tkinter as tk
    from tkinter import filedialog, messagebox
    window = tk.Tk()
    window.withdraw()
    try:
        if (HOME / SELECT).exists() and messagebox.askyesno(
                "Agent Lab", "Return to the previous compatible build?\nChoose No to select an update folder."):
            return None
        path = filedialog.askdirectory(title="Choose the reviewed Agent Lab Update folder")
        return Path(path) if path else False
    finally:
        window.destroy()


def main():
    if sys.argv[1:2] == ["probe"]:
        probe(Path(sys.argv[2]), Path(sys.argv[3]))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("develop").add_argument("target", type=Path)
    review = commands.add_parser("review")
    review.add_argument("record", type=Path)
    review.add_argument("--include", action="append", default=[])
    transfer = commands.add_parser("export")
    transfer.add_argument("record", type=Path)
    transfer.add_argument("target", type=Path)
    update = commands.add_parser("update")
    update.add_argument("folder", type=Path, nargs="?")
    update.add_argument("--previous", action="store_true")
    args = parser.parse_args()
    if args.command == "develop":
        print("Development baseline", develop(HOME, local(args.target)))
    elif args.command == "review":
        record = proposal(HOME, args.include)
        separate(HOME, args.record)
        with args.record.open("xb") as stream:
            stream.write(encode(record))
        print("Review candidate", record["build"])
        show(inventory(HOME), hashes(record["files"]))
    elif args.command == "export":
        approved = read_json(args.record)
        export(HOME, local(args.target), approved)
        print("Verified local export", approved["build"])
    else:
        folder = None if args.previous else (args.folder or choose())
        if folder is False:
            print("Cancelled.")
            return
        if folder:
            folder = local(folder)
        plan = preview(HOME, folder)
        print("Destination", HOME, "\nCurrent", plan["from"]["active"]["id"], "\nIncoming", plan["id"])
        print("Preserved in place: settings, history, private Skills, workspaces, dependencies and Git state.")
        if not plan["changes"]:
            print("Unchanged.")
            return
        for name in plan["changes"]:
            print(" ", name)
        print("Use only a reviewed local build. Stop Agent Lab normally before confirming.")
        print("A rollback changes code only. It cannot reverse data writes.")
        if input("Type APPLY to switch, or press Enter to cancel. ").strip() != "APPLY":
            print("Cancelled.")
            return
        print(switch(HOME, folder, plan), "Run Start.bat.")


def show(base, entries):
    for name, value in entries.items():
        if base.get(name) != value:
            print(" ", name)


if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))
    try:
        main()
    except (Hold, ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError, EOFError) as exc:
        if isinstance(exc, OSError) and os.name == "nt" and (
                getattr(exc, "winerror", None) == 206 or len(str(exc.filename or "")) >= 260):
            print("Blocked. A path is too long. Use a shorter installation or update location and retry.")
        else:
            print("Blocked.", str(exc) if isinstance(exc, Hold) else "Check the folder, environment and inventory.")
        raise SystemExit(1)
