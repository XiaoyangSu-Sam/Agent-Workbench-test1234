"""Build the maintainer's transfer ZIP or verify an extracted copy using local files."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile


# This accepted intermediate source is available in the release history by commit.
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
VERSION = "0.13.9"
ARCHIVE_NAME = "BAT-Agent-migration-v" + VERSION + ".zip"
INDEX = "LOCAL-PACKAGE.json"


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def verify(folder):
    folder = Path(folder).resolve(strict=True)
    if __package__:
        from . import portable_update as transfer
    else:
        import portable_update as transfer
    index = transfer.read_object(transfer.clean_path(folder, INDEX).read_text(encoding="utf-8"))
    if index.get("version") != VERSION or not isinstance(index.get("files"), dict):
        raise ValueError("Invalid local package index.")
    expected = index["files"]
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}
    if actual != set(expected) | {INDEX}:
        raise ValueError("Unexpected or missing package files.")
    for name, wanted in expected.items():
        member = transfer.clean_path(folder, name)
        if not member.resolve(strict=True).is_relative_to(folder) or digest(member.read_bytes()) != wanted:
            raise ValueError("Package checksum mismatch: " + name)
    if "format" in index:
        manifest = transfer.read_object((folder / "reference" / MANIFEST).read_text(encoding="utf-8"))
        if (index["format"] != FORMAT or index["revision"] != expected["reference/"+MANIFEST]
                or len({n.casefold() for n in manifest}) != len(manifest)
                or set(index["baselines"]) != BASELINES
                or index.get("edition") != "voice-input"
                or manifest != {n[10:]:h for n,h in expected.items() if n.startswith("reference/")
                                and n != "reference/"+MANIFEST}):
            raise ValueError("Invalid source inventory.")
        for name in manifest:
            transfer.source_path(folder/"reference", name)
        for changes in index["baselines"].values():
            for name, h in changes.items():
                if name not in {*manifest, MANIFEST} or (h is not None and expected.get("base/"+h+".txt") != h):
                    raise ValueError("Invalid comparison file: "+name)
    return {"version": VERSION, "revision": index["revision"], "verified_files": len(expected)}


FORMAT = "agent-lab-snapshot-v1"
PRIOR_SHA = "7d921dc3228490142ede56737d6183db78487c7d0740546a3a2c00e331a0faef"
BASELINES = {"update-notification", "scoped-autonomy", "tabs", "intelligence", "browser",
             "0.13.8", "0.13.7", "0.13.5"}
MANIFEST = "SOURCE-MANIFEST.json"


def previous_sources(archive):
    """Import trusted release preimages once on the builder. The receiver needs only the finished ZIP."""
    if __package__:
        from . import portable_update as transfer
    else:
        import portable_update as transfer
    raw = Path(archive).read_bytes()
    if digest(raw) != PRIOR_SHA:
        raise ValueError("Build this edition from the reviewed v0.13.8 Update Notification ZIP.")
    with zipfile.ZipFile(io.BytesIO(raw)) as prior:
        index = transfer.read_object(prior.read(INDEX).decode())
        files = index["files"]
        if (index["version"] != "0.13.8" or index["edition"] != "update-notification"
                or set(index["baselines"]) != BASELINES - {"update-notification"}
                or len(prior.namelist()) != len(files)+1
                or any(digest(prior.read(n)) != h for n,h in files.items())):
            raise ValueError("Invalid previous archive.")
        current = {n[10:]:prior.read(n) for n in files if n.startswith("reference/")}
        if json.loads(current[MANIFEST]) != {n:digest(b) for n,b in current.items() if n != MANIFEST}:
            raise ValueError("Incomplete prior reference.")
        snapshots = {"update-notification": current}
        for alias, changes in index["baselines"].items():
            original = current.copy()
            for name, key in changes.items():
                if key is None:
                    original.pop(name)
                else:
                    data = prior.read("base/"+key+".txt")
                    if digest(data) != key:
                        raise ValueError("Invalid source ancestor.")
                    original[name] = data
            snapshots[alias] = original
        return snapshots


def build(repo, baseline, output):
    """Export a complete reviewed working tree. Never enumerate private additions or consult the Git index."""
    if __package__:
        from . import deploy, portable_update as transfer
    else:
        import deploy, portable_update as transfer
    repo = Path(repo).resolve(strict=True)
    output = Path(output).resolve()
    output.mkdir(exist_ok=True, parents=True)
    archive = output / ARCHIVE_NAME
    checksum = output / (ARCHIVE_NAME + ".sha256")
    prompt = output / f"Agent-Lab-Copilot-Upgrade-v{VERSION}.txt"
    if any(p.exists() for p in (archive, checksum, prompt)):
        raise ValueError("Choose a fresh output folder.")
    manifest = deploy.verify_source(repo)
    prior = previous_sources(baseline)
    final = {n:transfer.source_path(repo,n).read_bytes() for n in [*manifest, MANIFEST]}
    if (json.loads(final[MANIFEST]) != {n:digest(b) for n,b in final.items() if n != MANIFEST}
            or set(prior["update-notification"]).difference(final)
            or final["agent_harness/__init__.py"].decode().strip() != f'__version__ = "{VERSION}"'):
        raise ValueError("Source changed, omitted a release file or has a different version.")
    payload = {"START-HERE.md": final[f"docs/updates/v{VERSION}.md"],
               "COPILOT.txt": final["docs/updates/local-copilot.txt"],
               "package_tools.py": final["scripts/package_migration.py"],
               "reconcile_update.py": final["scripts/reconcile_update.py"],
               "portable_update.py": final["scripts/portable_update.py"]}
    if payload["COPILOT.txt"].strip() not in final["COPILOT_SETUP.md"]:
        raise ValueError("The two Copilot instructions differ.")
    payload.update({"reference/"+n:b for n,b in final.items()})
    bases = {}
    for alias, old in prior.items():
        differences = {}
        for name, data in sorted(final.items()):
            original = old.get(name)
            if original == data:
                continue
            differences[name] = digest(original) if original is not None else None
            if original is not None:
                payload["base/"+digest(original)+".txt"] = original
        bases[alias] = differences
    revision = digest(final[MANIFEST])
    latest = "update-notification"
    lines = ["Agent Lab v"+VERSION+" | Voice Input", "Source manifest SHA-256 "+revision, "",
             f"Changes from baseline {latest}. The reference contains the complete source."]
    lines.extend(("A  " if h is None else "M  ")+n for n,h in bases[latest].items())
    payload["CHANGES.txt"] = ("\n".join(lines)+"\n").encode()
    index = dict(format=FORMAT, version=VERSION, edition="voice-input", revision=revision, baselines=bases,
                 files={n:digest(b) for n,b in payload.items()})
    payload[INDEX] = (json.dumps(index, indent=2, sort_keys=True)+"\n").encode()
    with zipfile.ZipFile(archive, "x") as zipped:
        for name in sorted(payload):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            zipped.writestr(info, payload[name], compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(archive) as zipped:
        if (len(zipped.namelist()) != len(payload)
                or any(zipped.read(n) != b for n,b in payload.items())):
            raise ValueError("Archive verification failed.")
    sha = digest(archive.read_bytes())
    checksum.write_bytes((sha+"  "+archive.name+"\n").encode("ascii"))
    prompt.write_bytes(payload["COPILOT.txt"])
    return dict(archive=str(archive), sha256=sha, revision=revision, source_files=len(manifest),
                changed=len(bases[latest]), entries=len(payload))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    local = commands.add_parser("verify")
    local.add_argument("folder", type=Path)
    review = commands.add_parser("reconcile", help="Preview one three-way integration")
    review.add_argument("folder", type=Path)
    review.add_argument("destination", type=Path)
    review.add_argument("--write", action="store_true", help="Apply a conflict-free preview in place")
    review.add_argument("--project-only", action="store_true",
                        help="Keep packaging materials out of the project and report locally maintained files separately")
    review.add_argument("--voice-only", action="store_true",
                        help="With --project-only, apply only dictation and the version change")
    maintainer = commands.add_parser("build")
    maintainer.add_argument("repo", type=Path)
    maintainer.add_argument("baseline", type=Path, help="Previously released v0.13.8 Update Notification ZIP")
    maintainer.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "build":
            result = build(args.repo, args.baseline, args.output)
        else:
            result = verify(args.folder)
            if args.action == "reconcile":
                if __package__:
                    from .reconcile_update import reconcile
                else:
                    from reconcile_update import reconcile
                result.update(reconcile(args.folder, args.destination, args.write, project_only=args.project_only,
                                        voice_only=args.voice_only))
        print(json.dumps(result, indent=2))
        if result.get("manual"):
            parser.exit(2, "Overlapping changes need manual integration. No files were written.\n")
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Package check failed: {exc}\n")


if __name__ == "__main__":
    main()
