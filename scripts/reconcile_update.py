"""Preview one integrated source against a local variant without using the Git index."""
from pathlib import Path
import re
import subprocess
import tempfile

if __package__:
    from . import portable_update as transfer
else:
    import portable_update as transfer


# These files shipped separately in the earlier Windows distribution.
WINDOWS_BASE = {
    "Start.bat": "962c97ceaee27ed801ebdfd3911938f27ca22e5048ebb1d4f35b8f29ed291035",
    "Stop.bat": "f9731c852dfbb6006322895ca2ec851e3070357920f49cdaa77dc5621cb76369",
    "scripts/windows_launch.cmd": "db591250c1a3568fe30e80e175d731cc34562bb6e4ca35b1c3564b96a4c847cc",
    "scripts/windows_launcher.py": "60c63d34d69577cb0ac9c3b49991f4f79d2c269b6d130ac5cd975ebe09cc813f",
}
VERSION_FILES = {"agent_harness/__init__.py", "pyproject.toml", "uv.lock", "web/package.json", "web/package-lock.json"}
PACKAGING = {"COPILOT_SETUP.md", "scripts/package_migration.py", "scripts/reconcile_update.py",
             "scripts/portable_update.py", "agent_harness/tests/test_package_release.py"}
MAINTAIN_LOCALLY = {"AGENTS.md", "README.md", "README_AGENT.md", "CHANGELOG.md", "SOURCE-MANIFEST.json",
                     "docs/development.md", "docs/existing-environment.md", "docs/implementation-plan-v0.11.md",
                     "docs/confluence-reading.md", "docs/user-guide.md", "docs/deployment-checklist.md"}


def merge_text(name, current, base, incoming):
    if current == incoming:
        return "present", current
    if incoming is None:
        return "manual", None
    if current == base or (name in WINDOWS_BASE and transfer.sha(current) == WINDOWS_BASE[name]):
        return "apply", incoming
    if current is None or base is None or name == "SOURCE-MANIFEST.json":
        return "manual", None
    # A version-only drift can be distinguished from local changes to the same metadata.
    if name in VERSION_FILES and current == base.replace('"0.13.5"', '"0.13.6"'):
        return "version", incoming
    with tempfile.TemporaryDirectory(prefix="agent-lab-merge-") as workspace:
        paths = []
        for label, text in (("local", current), ("base", base), ("update", incoming)):
            path = Path(workspace) / label
            path.write_bytes(text.encode())
            paths.append(str(path))
        try:
            merged = subprocess.run(["git", "merge-file", "-p", *paths], cwd=workspace, timeout=20,
                                    stdin=subprocess.DEVNULL, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            return "manual", None
        if merged.returncode != 0:
            return "manual", None
        result = transfer.normalized(merged.stdout)
        return ("present" if result == current else "merged"), result


def _historical(folder, root, minor):
    stages = ["M19", "M20", "M21"] if minor in {"5", "6"} else ["M20", "M21"]
    # The original v0.13.8 and its Browser Use update share a version string.
    # Retain the M20 check for partial installations and use the M21 base for existing customizations.
    refreshed_bases = {}
    changes = {}
    previous = None
    for stage in stages:
        index = transfer.read_index((folder / "stages" / stage / "UPDATE.json").read_text(encoding="utf-8"), root)
        if previous is not None and previous != index["base"]:
            raise ValueError("Discontinuous migration stages.")
        previous = index["revision"]
        for entry in index["files"]:
            name = entry["path"]
            before = transfer.normalized((folder / "base" / stage / name).read_bytes()) if entry["before"] else None
            if transfer.sha(before) != entry["before"]:
                raise ValueError(f"{stage} baseline mismatch: " + name)
            if stage == "M21" and minor == "8" and before is not None:
                refreshed_bases[name] = before
            if name in changes:
                original, middle = changes[name]
                if middle != entry["before"]:
                    raise ValueError("Discontinuous file history: " + name)
            else:
                original = before
            changes[name] = original, entry["after"]
    return changes, refreshed_bases


NOTIFICATION_PATHS = {
    "agent_harness/server.py", "agent_harness/static/app.js", "agent_harness/static/style.css",
    "agent_harness/startup_notice.py", "agent_harness/static/update-notice.js",
    "agent_harness/tests/test_update_notification.py", "config/update-notifications.yaml.example",
    "docs/update-notifications.md", "scripts/update-notification-smoke.cjs",
    *("agent_harness/update_notification/" + name for name in
      ("__init__.py", "readers.py", "process.py", "listing.js", "sharepoint.ps1")),
}


NOTICE_VERSION_TEST = "agent_harness/tests/test_update_notification.py"
VOICE_PATHS = VERSION_FILES | {
    "agent_harness/server.py", "agent_harness/voice.py", "agent_harness/voice_worker.py",
    "agent_harness/speech_pack.py", "agent_harness/tests/test_voice.py",
    "agent_harness/tests/test_speech_pack.py", "scripts/voice-workbench-smoke.cjs",
    "scripts/build_voice_pack.py", "docs/voice-input.md",
    *("agent_harness/static/" + name for name in
      ("app.js", "index.html", "ui.js", "voice.js", "voice.css", "voice-capture.js")),
}


def _snapshot(folder, root, minor, index, notification_only=False, voice_only=False):
    # Select the matching source lineage even where editions share the same version.
    baseline = "0.13."+("5" if minor=="6" else minor)
    if minor == "8":
        signature = ("agent_harness/edge_controls.py", "agent_harness/runtime/edge_task.py",
                     "agent_harness/edge_actions.py")
        if any(transfer.source_path(root, name).is_file() for name in signature):
            baseline = "browser"
    bases = index["baselines"]
    if (baseline == "browser" and "intelligence" in bases and
            all(transfer.source_path(root, name).is_file() for name in
                ("agent_harness/browser_semantics.py", "agent_harness/runtime/browser_plan.py"))):
        baseline = "intelligence"
    if baseline == "intelligence" and "tabs" in bases:
        native = transfer.source_path(root, "agent_harness/work_edge.py")
        ui = transfer.source_path(root, "agent_harness/work_edge_uia.py")
        if (native.is_file() and ui.is_file() and b"def _approving_window(" in native.read_bytes()
                and b"def _select_task(" in ui.read_bytes()):
            baseline = "tabs"
    if notification_only:
        # Use only the feature's immediate preimage, even on a customized earlier host.
        baseline = "scoped-autonomy"
    elif baseline == "tabs" and "scoped-autonomy" in bases:
        authority = transfer.source_path(root, "agent_harness/runtime/authorization.py")
        if authority.is_file() and b"class TurnAuthority:" in authority.read_bytes():
            baseline = "scoped-autonomy"
    if voice_only or minor == "9" or (
            baseline == "scoped-autonomy" and not notification_only and "update-notification" in bases
            and transfer.source_path(root, "agent_harness/startup_notice.py").is_file()):
        # Compare shared host files against the immediate parent, even when the
        # destination omitted notifications or customized their presentation.
        baseline = "update-notification"
    if index.get("format") != "agent-lab-snapshot-v1" or baseline not in bases:
        raise ValueError("Unsupported reference or receiving version.")
    changes = {}
    # Read old versions as evidence only. Each file has one common ancestor and one final target.
    for name, source in bases[baseline].items():
        if (notification_only and name not in NOTIFICATION_PATHS | MAINTAIN_LOCALLY | PACKAGING
                and not name.startswith("docs/updates/")):
            raise ValueError("File outside notification scope: " + name)
        if (voice_only and name not in VOICE_PATHS | MAINTAIN_LOCALLY | PACKAGING | {NOTICE_VERSION_TEST}
                and not name.startswith("docs/updates/")):
            raise ValueError("File outside voice scope: " + name)
        dest = transfer.source_path(root, name)
        # Pin the installed version in the existing release fixture only.
        # A host without the notification suite should acquire no part of it.
        if voice_only and name == NOTICE_VERSION_TEST and not dest.exists():
            continue
        before = None
        if source is not None:
            if not re.fullmatch("[a-f0-9]{64}",source):
                raise ValueError("Invalid comparison checksum.")
            data = (folder / "base" / (source+".txt")).read_bytes()
            if transfer.file_hash(data) != source:
                raise ValueError("Invalid ancestor: "+name)
            before = transfer.normalized(data)
        incoming = (folder / "reference" / name).read_bytes()
        if transfer.file_hash(incoming) != index["files"]["reference/"+name]:
            raise ValueError("Invalid reference: "+name)
        changes[name] = before, transfer.sha(transfer.normalized(incoming))
    return baseline, changes


def reconcile(package, destination, write=False, *, project_only=False, notification_only=False, voice_only=False):
    """Caller verifies the entire package before entry. Overlaps block the whole write."""
    folder = Path(package).resolve(strict=True)
    root = Path(destination).resolve(strict=True)
    if root.is_relative_to(folder) or not transfer.source_path(root, "pyproject.toml").is_file():
        raise ValueError("Choose the receiving checkout, outside the package itself.")
    version = transfer.source_path(root, "agent_harness/__init__.py").read_text(encoding="utf-8-sig")
    match = re.search(r"""(?m)^__version__\s*=\s*["']0\.13\.([56789])["']\s*$""", version)
    if not match:
        raise ValueError("Reconcile requires a v0.13.5 through v0.13.9 checkout. Inspect other versions manually.")
    package_index = folder / "LOCAL-PACKAGE.json"
    index = transfer.read_object(package_index.read_text(encoding="utf-8")) if package_index.exists() else {}
    if notification_only and (not project_only or index.get("edition") != "update-notification"
                              or index.get("format") != "agent-lab-snapshot-v1"):
        raise ValueError("Use the Update Notification snapshot with --project-only --notification-only.")
    if voice_only and (not project_only or notification_only or index.get("edition") != "voice-input"
                       or index.get("format") != "agent-lab-snapshot-v1"):
        raise ValueError("Use the Voice Input snapshot with --project-only --voice-only.")
    if match[1] == "9" and index.get("edition") != "voice-input":
        raise ValueError("Cannot apply an earlier release to v0.13.9.")
    baseline = ""
    if "format" in index:
        baseline, changes = _snapshot(folder, root, match[1], index, notification_only, voice_only)
        refreshed_bases = {}
    else:
        changes, refreshed_bases = _historical(folder, root, match[1])
    summary = {kind: [] for kind in ("apply", "version", "merged", "present", "manual", "written")}
    if baseline:
        summary.update(baseline=baseline, review=[])
    if project_only:
        summary.update(packaging=[], maintain_locally=[])
    planned = {}
    for name, (base, after) in changes.items():
        if project_only and (name in PACKAGING or name.startswith("docs/updates/")):
            summary["packaging"].append(name)
            continue
        if project_only and name in MAINTAIN_LOCALLY:
            summary["maintain_locally"].append(name)
            continue
        dest = transfer.source_path(root, name)
        if dest.is_relative_to(folder):
            raise ValueError("Destination overlaps the extracted package.")
        incoming = transfer.normalized((folder / "reference" / name).read_bytes()) if after else None
        if transfer.sha(incoming) != after:
            raise ValueError("Final reference mismatch: " + name)
        raw = dest.read_bytes() if dest.exists() else None
        try:
            current = transfer.normalized(raw) if raw is not None else None
            if current != base and name in refreshed_bases:
                base = refreshed_bases[name]
            if baseline and current != base and current != incoming:
                summary["review"].append(name)
            kind, merged = merge_text(name, current, base, incoming)
        except ValueError:
            kind, merged = "manual", None
        summary[kind].append(name)
        if kind in {"apply", "version", "merged"}:
            if raw and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""):
                merged = merged.replace("\n", "\r\n")
            planned[name] = raw, merged.encode()
    if write and not summary["manual"]:
        # Reject drift before the first write, then check again just before each replacement.
        for name, (raw, _) in planned.items():
            dest = transfer.source_path(root, name)
            if (dest.read_bytes() if dest.exists() else None) != raw:
                raise ValueError("File changed during integration. Reinspect the checkout: " + name)
        # Write the version indicator last.
        for name in sorted(planned, key=lambda n: n == "agent_harness/__init__.py"):
            raw, data = planned[name]
            dest = transfer.source_path(root, name)
            if (dest.read_bytes() if dest.exists() else None) != raw:
                raise ValueError("File changed during integration. Reinspect the checkout: " + name)
            transfer.replace_file(dest, data)
            summary["written"].append(name)
    return summary
