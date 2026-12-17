"""Compare the applicable extracted stages with a local variant, without using the Git index."""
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
                     "docs/development.md", "docs/existing-environment.md"}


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


def reconcile(package, destination, write=False, *, project_only=False):
    """Caller verifies the entire package before entry. Overlaps block the whole write."""
    folder = Path(package).resolve(strict=True)
    root = Path(destination).resolve(strict=True)
    if root.is_relative_to(folder) or not transfer.source_path(root, "pyproject.toml").is_file():
        raise ValueError("Choose the receiving checkout, outside the package itself.")
    version = transfer.source_path(root, "agent_harness/__init__.py").read_text(encoding="utf-8-sig")
    match = re.search(r"""(?m)^__version__\s*=\s*["']0\.13\.([5678])["']\s*$""", version)
    if not match:
        raise ValueError("Reconcile requires a v0.13.5 through v0.13.8 checkout. Integrate earlier stages first.")
    stages = ["M19", "M20", "M21"] if match[1] in {"5", "6"} else ["M20", "M21"]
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
            if stage == "M21" and match[1] == "8" and before is not None:
                refreshed_bases[name] = before
            if name in changes:
                original, middle = changes[name]
                if middle != entry["before"]:
                    raise ValueError("Discontinuous file history: " + name)
            else:
                original = before
            changes[name] = original, entry["after"]
    summary = {kind: [] for kind in ("apply", "version", "merged", "present", "manual", "written")}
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
            kind, merged = merge_text(name, current, base, incoming)
        except ValueError:
            kind, merged = "manual", None
        summary[kind].append(name)
        if kind in {"apply", "version", "merged"}:
            if raw and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""):
                merged = merged.replace("\n", "\r\n")
            planned[name] = raw, merged.encode()
    if write and not summary["manual"]:
        # Revalidate paths immediately before replacement. Write the version indicator last.
        for name in sorted(planned, key=lambda n: n == "agent_harness/__init__.py"):
            raw, data = planned[name]
            dest = transfer.source_path(root, name)
            if (dest.read_bytes() if dest.exists() else None) != raw:
                raise ValueError("File changed during integration. Reinspect the checkout: " + name)
            transfer.replace_file(dest, data)
            summary["written"].append(name)
    return summary
