"""Verify and merge a single Agent Lab source release, using the working tree only."""
import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


# Retain published comparison labels for tests and older source tools.
V0114_COMMIT = "0ea392bf04e002f396b1400977d907014ed6b3d8"


BASES = (
    ("v076", "v0.7.5", "v0.7.6"),
    ("v077", "v0.7.6", "v0.7.7"),
    ("M0", "v0.7.7", "7b0bab4c09b8fa2abab6f78f06a3f45cad16bcef"),
    ("M1", "7b0bab4c09b8fa2abab6f78f06a3f45cad16bcef", "ab67cddca41c1aa55e70fa3e28b36ec1a7ebcf74"),
    ("M2", "ab67cddca41c1aa55e70fa3e28b36ec1a7ebcf74", "v0.8.0"),
    ("M3", "v0.8.0", "v0.8.1"),
    ("M4", "v0.8.1", "v0.9.0"),
    ("M5", "v0.9.0", "2902ba16b0f9aa340d262eb7674e7051354ed258"),
    ("M6", "2902ba16b0f9aa340d262eb7674e7051354ed258", "v0.10.1"),
    ("M7", "v0.10.1", "v0.11.0"),
    ("M8", "v0.11.0", "v0.11.1"),
    ("M9", "v0.11.1", "v0.11.2"),
    ("M10", "v0.11.2", "v0.11.3"),
    ("M11", "v0.11.3", V0114_COMMIT),
    ("M12", V0114_COMMIT, "v0.12.0"),
    ("M13", "v0.12.0", "v0.13.0"),
    ("M14", "v0.13.0", "v0.13.1"),
    ("M15", "v0.13.1", "v0.13.2"),
    ("M16", "v0.13.2", "v0.13.3"),
    ("M17", "v0.13.3", "v0.13.4"),
    ("M18", "v0.13.4", "v0.13.5"),
    ("M19", "v0.13.5", "v0.13.7"),
    ("M20", "v0.13.7", "v0.13.8"),
    ("M21", "v0.13.8", None),
)
VERSION = "0.13.10"
EDITION = "voice-recovery"
FORMAT = "agent-lab-unified-v1"
INDEX = "LOCAL-PACKAGE.json"
MANIFEST = "SOURCE-MANIFEST.json"
ARCHIVE_NAME = "BAT-Agent-migration-v" + VERSION + ".zip"
PACK = "offline-voice/Agent-Lab-Voice-English-Chinese-v1-win-x64-cp312.zip"
PACK_SHA = "4efc9f2cbcbc7dc69ed9e662243caecd542288cf378fa8f97ae46830774c5fcc"
PIN = "@INDEX_PIN@"
INIT = "agent_harness/__init__.py"
CONTROLS = {"AGENTS.md", "README.md", "README_AGENT.md", "CHANGELOG.md", "SECURITY.md",
            "docs/deployment-checklist.md", "docs/implementation-plan-v0.11.md",
            "docs/existing-environment.md", "docs/development.md", "docs/user-guide.md"}
VERSIONS = {INIT, "pyproject.toml", "uv.lock", "web/package.json", "web/package-lock.json"}


def digest(raw):
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def inspect(path, directory):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
            and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
            "Use ordinary directories and single-link files only.")
    return info


def root_path(folder):
    path = Path(os.path.abspath(folder))
    for parent in [*reversed(path.parents), path]:
        inspect(parent, True)
    return path.resolve(strict=True)


def verified(folder):
    inspect(folder / INDEX, False)
    raw = (folder / INDEX).read_bytes()
    index = json.loads(raw)
    require(raw == encoded(index) and index["format"] == FORMAT and index["version"] == VERSION
            and index["edition"] == EDITION, "Wrong release or altered package index.")
    expected = index["files"]
    tool_sha = expected.pop("package_tools.py")
    pin = digest(encoded(index))
    if PIN.startswith("@"):
        # The source copy can check the top-level tool against this exact implementation.
        tool = Path(__file__).read_bytes().replace(PIN.encode(), pin.encode())
        require(digest(tool) == tool_sha, "Wrong release tool.")
    else:
        require(pin == PIN and digest(Path(__file__).read_bytes()) == tool_sha,
                "Package tool or index mismatch.")
    expected["package_tools.py"] = tool_sha
    seen = {}
    def scan(directory):
        for item in directory.iterdir():
            if item.is_dir():
                inspect(item, True)
                scan(item)
                continue
            inspect(item, False)
            name = item.relative_to(folder).as_posix()
            if name == INDEX:
                continue
            require(name in expected or name == PACK, "Unexpected file in extracted package.")
            if name == PACK:
                with item.open("rb") as handle:
                    require(hashlib.file_digest(handle, "sha256").hexdigest() == PACK_SHA,
                            "Unexpected offline speech pack. Check the original release digest.")
                continue
            data = item.read_bytes()
            require(digest(data) == expected[name], "Incorrect package bytes at " + name)
            seen[name] = data
    scan(folder)
    require(seen.keys() == expected.keys(), "Missing package files.")
    ref = {n[10:]: b for n, b in seen.items() if n.startswith("reference/")}
    manifest = json.loads(ref[MANIFEST])
    require(digest(ref[MANIFEST]) == index["revision"] and
            manifest == {n: digest(b) for n, b in ref.items() if n != MANIFEST}, "Invalid source inventory.")
    require(ref["docs/updates/local-copilot.txt"] == seen["COPILOT.txt"]
            and seen["COPILOT.txt"].strip() in ref["COPILOT_SETUP.md"], "Inconsistent receiving instructions.")
    for label, delta in index["baselines"].items():
        previous = manifest.copy()
        for name, sha in delta.items():
            require(name in ref, "Unknown comparison path.")
            if name == MANIFEST:
                continue
            if sha is None:
                del previous[name]
            else:
                require(expected["base/" + sha + ".txt"] == sha, "Invalid comparison at " + name)
                previous[name] = sha
        before = seen["base/" + delta[MANIFEST] + ".txt"]
        require(digest(before) == delta[MANIFEST] and json.loads(before) == previous,
                "Cannot reconstruct comparison " + label)
    seen[INDEX] = raw
    return index, seen, ref


def summary(folder, index, ref):
    return dict(version=VERSION, edition=EDITION, revision=index["revision"], verified_files=len(index["files"]),
                reference_files=len(ref), offline_voice="verified" if (folder / PACK).is_file() else "absent")


def verify(folder):
    folder = root_path(folder)
    index, _, ref = verified(folder)
    return summary(folder, index, ref)


def assets(folder):
    """Return source, checksum and prompt bytes without creating an archive on disk."""
    _, files, _ = verified(root_path(folder))
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in sorted(files.items()):
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    data = stream.getvalue()
    with ZipFile(BytesIO(data)) as archive:
        require(archive.namelist() == sorted(files) and all(archive.read(n) == b for n, b in files.items()),
                "Source archive readback failed.")
    return {ARCHIVE_NAME: data, ARCHIVE_NAME + ".sha256": (digest(data) + "  " + ARCHIVE_NAME + "\n").encode(),
            f"Agent-Lab-Copilot-Upgrade-v{VERSION}.txt": files["COPILOT.txt"]}


def read_local(root, folder, name):
    path = root / name
    require(not path.is_relative_to(folder), "Package overlaps source paths.")
    current = root
    try:
        for part in Path(name).parts[:-1]:
            current /= part
            inspect(current, True)
        inspect(path, False)
        return path.read_bytes()
    except FileNotFoundError:
        return None


def normalized(data):
    if data is None:
        return None
    return data.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")


def compare(current, original, incoming):
    """Use Git's standalone merge-file on disposable text. No checkout, index or Git object writes."""
    if current == incoming:
        return "present", current
    if current == original:
        return "apply", incoming
    if current is None or original is None:
        return "manual", None
    git = shutil.which("git")
    if not git or any(b"\x00" in data for data in (current, original, incoming)):
        return "manual", None
    with tempfile.TemporaryDirectory(prefix="agent-lab-text-") as tmp:
        names = ("receiving", "ancestor", "incoming")
        for name, data in zip(names, (current, original, incoming)):
            (Path(tmp) / name).write_bytes(data)
        try:
            result = subprocess.run([git, "--no-optional-locks", "merge-file", "-p", *names],
                                    cwd=tmp, timeout=20, stdin=subprocess.DEVNULL, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            return "manual", None
    if result.returncode:
        return "manual", None
    return ("present" if result.stdout == current else "merged"), result.stdout


def choose_baseline(local):
    project = tomllib.loads(local["pyproject.toml"].decode("utf-8-sig"))["project"]
    version = re.search(rb"""(?m)^__version__\s*=\s*["'](0\.13\.(?:[5-9]|10))["']\s*$""", normalized(local[INIT]))
    require(project.get("name") == "bat-agent" and version and version[1].decode() == project["version"],
            "Review this version, project identity or mixed installation manually.")
    installed = project["version"]
    if installed == VERSION:
        return "current"
    if installed == "0.13.9":
        return ("post-voice-recovery-r1" if local["agent_harness/tests/test_run_observations.py"]
                else "voice-input")
    if installed != "0.13.8":
        return "0.13.5" if installed == "0.13.6" else installed
    if local["agent_harness/update_notification/session.py"]:
        return "complete-3"
    if local["agent_harness/startup_notice.py"]:
        return "update-notification"
    if b"class TurnAuthority:" in (local["agent_harness/runtime/authorization.py"] or b""):
        return "scoped-autonomy"
    if (b"def _approving_window(" in (local["agent_harness/work_edge.py"] or b"") and
            b"def _select_task(" in (local["agent_harness/work_edge_uia.py"] or b"")):
        return "tabs"
    if local["agent_harness/browser_semantics.py"] and local["agent_harness/runtime/browser_plan.py"]:
        return "intelligence"
    if local["agent_harness/edge_controls.py"]:
        return "browser"
    return "0.13.8"


def write_one(root, folder, name, old, data):
    path = root / name
    current = root
    for part in Path(name).parts[:-1]:
        current /= part
        current.mkdir(exist_ok=True)
        inspect(current, True)
    require(read_local(root, folder, name) == old, "Receiving file changed at " + name)
    if old is None:
        with path.open("xb") as handle:
            handle.write(data)
    else:
        mode = stat.S_IMODE(inspect(path, False).st_mode)
        require(mode & stat.S_IWUSR, "Read-only file at " + name)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".agent-lab-", delete=False) as handle:
            handle.write(data)
        tmp = Path(handle.name)
        tmp.chmod(mode)
        require(read_local(root, folder, name) == old, "Receiving file changed at " + name)
        os.replace(tmp, path)
    require(read_local(root, folder, name) == data, "Readback failed at " + name)


def reconcile(folder, root, index, seen, ref, write, report):
    require(not root.is_relative_to(folder) and not (
        root.name == "reference" and (root.parent / INDEX).exists()), "Use the receiving source outside the package.")
    get = lambda n: read_local(root, folder, n)
    local = {n: get(n) for n in ref}
    baseline = choose_baseline(local)
    report.update(baseline=baseline, mode="write" if write else "preview", apply=[], merged=[], present=[],
                  manual=[], review=[], maintain_locally=[])
    delta = index["baselines"].get(baseline, {})
    planned = {}
    for name in sorted(ref.keys() - {MANIFEST}):
        raw = local[name]
        current, incoming = normalized(raw), normalized(ref[name])
        if current == incoming:
            if name in delta:
                report["present"].append(name)
            continue
        if name not in delta:
            if current is None and name.startswith(("agent_harness/", "scripts/", "web/", "skills/")):
                report["manual"].append(name)
            else:
                report["maintain_locally"].append(name)
            continue
        sha = delta[name]
        original = normalized(seen["base/" + sha + ".txt"]) if sha else None
        if current != original:
            report["review"].append(name)
            if name in CONTROLS:
                report["maintain_locally"].append(name)
                continue
            if name in VERSIONS and baseline == "0.13.5" and original:
                original = original.replace(b'"0.13.5"', b'"0.13.6"') if b'"0.13.6"' in current else original
        kind, merged = compare(current, original, incoming)
        if kind in {"apply", "merged"}:
            if raw is not None and not inspect(root / name, False).st_mode & stat.S_IWUSR:
                kind = "manual"
            elif kind == "apply" and (raw is None or (sha and raw == seen["base/" + sha + ".txt"])):
                # Preserve the reviewed bytes of a new or unchanged source, including CRLF.
                planned[name] = ref[name]
            else:
                if raw and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""):
                    merged = merged.replace(b"\n", b"\r\n")
                if raw and raw.startswith(b"\xef\xbb\xbf"):
                    merged = b"\xef\xbb\xbf" + merged
                planned[name] = merged
        report[kind].append(name)
    # A reference inventory is valid only for a reviewed byte-identical receiving source.
    if local[MANIFEST] != ref[MANIFEST]:
        if (not report["manual"] and digest(local[MANIFEST]) == delta.get(MANIFEST) and delta.get(MANIFEST)
                and all(planned.get(n, local[n]) == b for n, b in ref.items() if n != MANIFEST)
                and inspect(root / MANIFEST, False).st_mode & stat.S_IWUSR):
            planned[MANIFEST] = ref[MANIFEST]
            report["apply"].append(MANIFEST)
        else:
            report["maintain_locally"].append(MANIFEST)
    require(not report["manual"], "Review all conflicts and applicable changes manually. No writes made.")
    if write:
        require(all(get(n) == data for n, data in local.items()), "Receiving source changed. Inspect before retry.")
        for name in sorted(planned, key=lambda n: (n == MANIFEST, n == INIT, n == "pyproject.toml", n)):
            if name == MANIFEST:
                require(all(get(n) == data for n, data in ref.items() if n != MANIFEST), "Source changed during merge.")
            write_one(root, folder, name, local[name], planned[name])
            report["written"].append(name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("verify").add_argument("folder")
    merge = actions.add_parser("reconcile")
    merge.add_argument("folder")
    merge.add_argument("destination")
    merge.add_argument("--write", action="store_true")
    args = parser.parse_args()
    report = {"ok": False, "written": []}
    try:
        folder = root_path(args.folder)
        index, seen, ref = verified(folder)
        report.update(summary(folder, index, ref))
        if args.action == "reconcile":
            reconcile(folder, root_path(args.destination), index, seen, ref, args.write, report)
        report["ok"] = True
    except ValueError as exc:
        report["error"] = str(exc)
    except (OSError, KeyError, TypeError, AttributeError, RecursionError):
        report["error"] = "Inspect package integrity, project identity, paths and local access before retrying."
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
