"""Compare an extracted M19 stage with a local variant, without using the Git index."""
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


def reconcile(package, destination, write=False):
    """Caller verifies the entire package before entry. Overlaps block the whole write."""
    folder = Path(package).resolve(strict=True)
    root = Path(destination).resolve(strict=True)
    if root.is_relative_to(folder) or not transfer.source_path(root, "pyproject.toml").is_file():
        raise ValueError("Choose the receiving checkout, outside the package itself.")
    version = transfer.source_path(root, "agent_harness/__init__.py").read_text(encoding="utf-8-sig")
    if not re.search(r"""(?m)^__version__\s*=\s*["']0\.13\.[567]["']\s*$""", version):
        raise ValueError("M19 requires a v0.13.5 or local v0.13.6 checkout, or a partial v0.13.7 integration.")
    index = transfer.read_index((folder / "stages/M19/UPDATE.json").read_text(encoding="utf-8"), root)
    summary = {kind: [] for kind in ("apply", "version", "merged", "present", "manual", "written")}
    planned = {}
    for entry in index["files"]:
        name = entry["path"]
        dest = transfer.source_path(root, name)
        if dest.is_relative_to(folder):
            raise ValueError("Destination overlaps the extracted package.")
        base = transfer.normalized((folder / "base/M19" / name).read_bytes()) if entry["before"] else None
        incoming = transfer.normalized((folder / "reference" / name).read_bytes()) if entry["after"] else None
        if (transfer.sha(base), transfer.sha(incoming)) != (entry["before"], entry["after"]):
            raise ValueError("M19 reference mismatch: " + name)
        raw = dest.read_bytes() if dest.exists() else None
        try:
            current = transfer.normalized(raw) if raw is not None else None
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
