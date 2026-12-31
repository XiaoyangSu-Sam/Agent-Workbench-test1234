import hashlib
import json
import shutil
import subprocess
import tomllib
import zipfile

import pytest

from agent_harness import __version__
from scripts import package_migration as migration
from scripts import package_release as release


def test_notification_only_uses_the_feature_delta_and_preserves_other_local_paths(tmp_path):
    from scripts.reconcile_update import reconcile

    root = tmp_path / "checkout"
    folder = root / "nested" / "package"
    (root / "agent_harness").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]")
    (root / "agent_harness/__init__.py").write_text('__version__ = "0.13.7"')
    (folder / "reference/agent_harness").mkdir(parents=True)
    (folder / "base").mkdir()
    host = "agent_harness/server.py"
    other = "agent_harness/runtime/turn.py"
    before = b"start()\n"
    after = before + b"notice()\n"
    key = migration.digest(before)
    (folder / "base" / (key + ".txt")).write_bytes(before)
    (folder / "reference" / host).write_bytes(after)
    (root / host).write_bytes(before)
    index = dict(format="agent-lab-snapshot-v1", edition="update-notification",
                 baselines={"0.13.7": {other: None}, "scoped-autonomy": {host: key}},
                 files={"reference/" + host: migration.digest(after)})
    (folder / migration.INDEX).write_text(json.dumps(index))
    options = dict(project_only=True, notification_only=True)
    assert reconcile(folder, root, **options)["apply"] == [host]
    assert (root / host).read_bytes() == before
    assert reconcile(folder, root, True, **options)["written"] == [host]
    assert not reconcile(folder, root, True, **options)["written"]
    assert not (root / other).exists()
    index["baselines"]["scoped-autonomy"][other] = None
    (folder / migration.INDEX).write_text(json.dumps(index))
    with pytest.raises(ValueError, match="scope"):
        reconcile(folder, root, True, **options)


def test_voice_only_preserves_local_notification_and_blocks_unrelated_paths(tmp_path):
    from scripts.reconcile_update import reconcile

    root, folder = tmp_path / "app", tmp_path / "package"
    (root / "agent_harness").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]")
    (folder / "reference/agent_harness").mkdir(parents=True)
    (folder / "base").mkdir()
    init = "agent_harness/__init__.py"
    host = "agent_harness/server.py"
    notice = "agent_harness/startup_notice.py"
    (root / notice).write_bytes(b"local_reader()")
    old = b"start()\nroute()\nwait()\n"
    changes = {init: (b'__version__ = "0.13.8"', b'__version__ = "0.13.9"'),
               host: (old, old + b"voice()\n"), "agent_harness/voice.py": (None, b"def voice(): pass")}
    bases = {}
    index = dict(format="agent-lab-snapshot-v1", edition="voice-input",
                 baselines={"update-notification": bases, "0.13.8": {notice: None}}, files={})
    for name, (before, after) in changes.items():
        (folder / "reference" / name).write_bytes(after)
        index["files"]["reference/" + name] = migration.digest(after)
        bases[name] = None
        if before:
            (root / name).write_bytes(before)
            bases[name] = migration.digest(before)
            (folder / "base" / (bases[name] + ".txt")).write_bytes(before)
    (folder / migration.INDEX).write_text(json.dumps(index))
    with pytest.raises(ValueError, match="project-only"):
        reconcile(folder, root, voice_only=True)
    opts = dict(project_only=True, voice_only=True)
    (root / host).write_bytes(b"local_reader()\n" + old)
    preview = reconcile(folder, root, **opts)
    assert preview["merged"] == [host] and not preview["written"]
    assert set(reconcile(folder, root, True, **opts)["written"]) == set(changes)
    assert (root / notice).read_bytes() == b"local_reader()"
    assert (root / host).read_bytes() == b"local_reader()\n" + changes[host][1]
    assert not reconcile(folder, root, True, **opts)["written"]
    bases[notice] = None
    (folder / migration.INDEX).write_text(json.dumps(index))
    with pytest.raises(ValueError, match="scope"):
        reconcile(folder, root, True, **opts)


def test_unified_snapshot_three_way_preview_overlap_and_repeat(tmp_path):
    from scripts.reconcile_update import reconcile

    root = tmp_path / "checkout"
    folder = root / "ignored" / "extracted"
    (folder / "reference" / "agent_harness").mkdir(parents=True)
    (folder / "base").mkdir()
    (root / "agent_harness").mkdir()
    (root / "pyproject.toml").write_text("[project]")
    (root / "agent_harness/__init__.py").write_text('__version__ = "0.13.8"\n')
    name = "agent_harness/edge_controls.py"
    another = "agent_harness/browser_semantics.py"
    before = b"enabled = 1\n\n# fields\n\n# local rules\n"
    key = migration.digest(before)
    (folder / "base" / (key+".txt")).write_bytes(before)
    (folder / "reference" / name).write_bytes(before.replace(b"1", b"2"))
    (folder / "reference" / another).write_bytes(b"ready = True\n")
    index = dict(format="agent-lab-snapshot-v1", baselines={"browser":{name:key, another:None}},
                 files={"reference/"+p:migration.digest((folder/"reference"/p).read_bytes()) for p in (name,another)})
    (folder / migration.INDEX).write_text(json.dumps(index))
    conflict = before.replace(b"1",b"3")
    (root / name).write_bytes(conflict)
    stopped = reconcile(folder,root,True,project_only=True)
    assert stopped["manual"] == [name] and not stopped["written"]
    assert (root / name).read_bytes() == conflict and not (root / another).exists()
    local = before + b"local = True\n"
    (root / name).write_bytes(local)
    preview = reconcile(folder,root,project_only=True)
    assert preview["review"] == preview["merged"] == [name] and not preview["written"]
    assert (root / name).read_bytes() == local and not (root / another).exists()
    assert len(reconcile(folder,root,True,project_only=True)["written"]) == 2
    assert (root / name).read_bytes() == local.replace(b"1",b"2")
    assert not reconcile(folder,root,True,project_only=True)["written"]
    (folder / "base" / (key+".txt")).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="ancestor"):
        reconcile(folder,root,True,project_only=True)



@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    for name, contents in {
        "pyproject.toml": '[project]\nversion = "1.0"\n',
        "agent_harness/__main__.py": "",
        "scripts/check_environment.py": "",
        "AGENTS.md": "Public guide",
    }.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents.encode())
    manifest = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in root.rglob("*") if path.is_file()}
    (root / release.MANIFEST).write_text(json.dumps(manifest))
    return root


def test_package_verifies_reviewed_files_and_ignores_local_additions(source):
    (source / "docs").mkdir()
    (source / "docs/draft.md").write_text("Private draft")
    (source / "AGENTS.md").write_text("Local instructions")
    with pytest.raises(ValueError, match="integrity"):
        release.package(source)
    (source / "AGENTS.md").write_bytes(b"Public guide")
    with zipfile.ZipFile(release.package(source)) as archive:
        assert "BAT-Agent/docs/draft.md" not in archive.namelist()
        assert archive.read("BAT-Agent/AGENTS.md") == b"Public guide"


@pytest.mark.skipif(not shutil.which("git"), reason="Maintainer workflow requires Git")
def test_refresh_uses_staged_bytes_and_only_named_additions(source):
    def git(*args):
        subprocess.run(["git", "-C", str(source), *args], check=True, capture_output=True)

    git("init")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "Seed")
    (source / "docs").mkdir()
    (source / "docs/guide.md").write_bytes(b"Reviewed guide")
    (source / "docs/draft.md").write_bytes(b"Unlisted draft")
    (source / "config").mkdir()
    (source / "config/model.yaml").write_bytes(b"local")
    git("add", ".")
    (source / "docs/guide.md").write_bytes(b"Working draft")
    before = (source / release.MANIFEST).read_bytes()
    with pytest.raises(ValueError, match="Invalid release"):
        release.refresh_manifest(source, ["config/model.yaml"])
    assert (source / release.MANIFEST).read_bytes() == before
    manifest = release.refresh_manifest(source, ["docs/guide.md"])
    assert manifest["docs/guide.md"] == hashlib.sha256(b"Reviewed guide").hexdigest()
    assert "docs/draft.md" not in manifest
    assert "config/model.yaml" not in manifest
    with pytest.raises(ValueError, match="integrity"):
        release.package(source)


def test_migration_stages_include_the_public_v0111_baseline():
    stages = {name: (start, end) for name, start, end in migration.BASES}
    assert stages["M7"] == ("v0.10.1", "v0.11.0")
    assert stages["M8"] == ("v0.11.0", "v0.11.1")
    assert stages["M9"] == ("v0.11.1", "v0.11.2")
    assert stages["M10"] == ("v0.11.2", "v0.11.3")
    assert stages["M11"] == ("v0.11.3", migration.V0114_COMMIT)
    assert stages["M12"] == (migration.V0114_COMMIT, "v0.12.0")
    assert stages["M13"] == ("v0.12.0", "v0.13.0")
    assert stages["M14"] == ("v0.13.0", "v0.13.1")
    assert stages["M15"] == ("v0.13.1", "v0.13.2")
    assert stages["M16"] == ("v0.13.2", "v0.13.3")
    assert stages["M17"] == ("v0.13.3", "v0.13.4")
    assert stages["M18"] == ("v0.13.4", "v0.13.5")
    assert stages["M19"] == ("v0.13.5", "v0.13.7")
    assert stages["M20"] == ("v0.13.7", "v0.13.8")
    assert stages["M21"] == ("v0.13.8", None)
    for previous, following in zip(migration.BASES, migration.BASES[1:]):
        assert previous[2] == following[1]
    assert migration.BASES[-1][2] is None


def test_release_metadata_points_to_the_same_local_package():
    root = release.ROOT
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    locked = next(package for package in lock["package"] if package["name"] == project["name"])
    assert project["version"] == locked["version"] == __version__ == migration.VERSION
    guide = root / "docs" / "updates" / f"v{migration.VERSION}.md"
    web = json.loads((root / "web" / "package.json").read_text(encoding="utf-8"))
    web_lock = json.loads((root / "web" / "package-lock.json").read_text(encoding="utf-8"))
    assert web["version"] == web_lock["version"] == web_lock["packages"][""]["version"] == migration.VERSION
    prompt = (guide.parent / "local-copilot.txt").read_text(encoding="utf-8").strip()
    assert migration.ARCHIVE_NAME in guide.read_text(encoding="utf-8")
    assert migration.ARCHIVE_NAME in prompt
    assert prompt in (root / "COPILOT_SETUP.md").read_text(encoding="utf-8")


def test_variant_reconciliation_is_preview_first_and_preserves_local_edits(tmp_path):
    from scripts import portable_update as transfer
    from scripts.reconcile_update import reconcile

    root = tmp_path / "app"
    package = root / "ignored" / "nested"
    (root / "agent_harness").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\n')
    init = "agent_harness/__init__.py"
    (root / init).write_bytes(b'__version__ = "0.13.6"\r\n')
    path = "agent_harness/server.py"
    base = b"old = 1\na = 0\nb = 0\nc = 0\nend = True\n"
    changes = {init: (b'__version__ = "0.13.5"\n', b'__version__ = "0.13.7"\n'),
               path: (base, base.replace(b"old = 1", b"old = 2")),
               "Start.bat": (None, b"@echo ready\n")}
    transfer.write_bundle(package / "stages/M19", "a" * 40, "b" * 40, changes)
    for name, (before, after) in changes.items():
        for prefix, content in [("base/M19", before), ("reference", after)]:
            if content:
                target = package / prefix / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
    second = {init: (changes[init][1], b'__version__ = "0.13.8"\n'),
              path: (changes[path][1], changes[path][1].replace(b"a = 0", b"a = 4")),
              "Update.bat": (None, b"@echo update\n")}
    transfer.write_bundle(package / "stages/M20", "b" * 40, "c" * 40, second)
    for name, (before, after) in second.items():
        for prefix, content in [("base/M20", before), ("reference", after)]:
            if content:
                target = package / prefix / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
    third = {path:(second[path][1], second[path][1].replace(b"b = 0", b"b = 5"))}
    transfer.write_bundle(package / "stages/M21", "c" * 40, "d" * 40, third)
    latest = package / "base/M21" / path
    latest.parent.mkdir(parents=True)
    latest.write_bytes(third[path][0])
    (package / "reference" / path).write_bytes(third[path][1])
    conflict = base.replace(b"old = 1", b"old = 3")
    (root / path).write_bytes(conflict)
    blocked = reconcile(package, root, write=True)
    assert blocked["manual"] == [path] and not blocked["written"]
    assert (root / path).read_bytes() == conflict and not (root / "Start.bat").exists()
    (root / path).write_bytes(base + b"custom = True\n")
    summary = reconcile(package, root)
    assert summary["merged"] == [path] and not summary["written"]
    assert b"0.13.6" in (root / init).read_bytes()
    assert len(reconcile(package, root, write=True)["written"]) == 4
    assert (root / path).read_bytes() == third[path][1] + b"custom = True\n"
    assert (root / init).read_bytes() == b'__version__ = "0.13.8"\r\n'
    assert not reconcile(package, root, write=True)["written"]
    (root / path).write_bytes(second[path][1] + b"custom = True\n")
    assert reconcile(package, root, write=True)["written"] == [path]
    assert (root / path).read_bytes() == third[path][1] + b"custom = True\n"
    (root / "Start.bat").write_bytes(b"@echo custom\n")
    (root / "Update.bat").write_bytes(b"@echo custom\n")
    assert reconcile(package, root, write=True)["manual"] == ["Update.bat"]
    assert (root / "Start.bat").read_bytes() == b"@echo custom\n"


def test_project_only_keeps_release_material_and_local_docs_out_of_the_write(tmp_path):
    from scripts import portable_update as transfer
    from scripts.reconcile_update import reconcile
    root, package = tmp_path / "app", tmp_path / "update"
    (root / "agent_harness").mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\n")
    (root / "agent_harness/__init__.py").write_text('__version__ = "0.13.8"\n')
    (root / "README.md").write_text("Project instructions")
    for stage, start, end, paths in [
        ("M20", "a", "b", ["README.md", "scripts/package_migration.py"]),
        ("M21", "b", "c", ["docs/updates/local-copilot.txt", "agent_harness/article_plan.py"]),
    ]:
        changes = {name: (None, b"new\n") for name in paths}
        transfer.write_bundle(package / "stages" / stage, start * 40, end * 40, changes)
        for name in paths:
            item = package / "reference" / name
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_bytes(b"new\n")
    result = reconcile(package, root, write=True, project_only=True)
    assert result["written"] == ["agent_harness/article_plan.py"]
    assert result["maintain_locally"] == ["README.md"]
    assert set(result["packaging"]) == {"docs/updates/local-copilot.txt", "scripts/package_migration.py"}
    assert not (root / "scripts").exists() and not (root / "docs").exists()
    assert (root / "README.md").read_text() == "Project instructions"
    assert not reconcile(package, root, write=True, project_only=True)["written"]


def test_cumulative_release_uses_one_entry_point_and_bilingual_pack():
    root = release.ROOT
    prompt = (root / "docs/updates/local-copilot.txt").read_text(encoding="utf-8")
    assert migration.VERSION == "0.13.10"
    assert migration.EDITION in prompt and migration.FORMAT in prompt and migration.PACK in prompt
    assert "--voice-only" not in prompt and "--notification-only" not in prompt
    assert "package_tools.py reconcile" in prompt and "AGENT_LAB_VOICE_PACK" in prompt
    assert "complete-3" in (root / "docs/updates/v0.13.10.md").read_text(encoding="utf-8")


def test_cumulative_release_selects_notification_variants_and_rejects_downgrade():
    init = "agent_harness/__init__.py"
    files = {"pyproject.toml": b'[project]\nname="bat-agent"\nversion="0.13.8"\n',
             init: b'__version__ = "0.13.8"\n', "agent_harness/startup_notice.py": b"reader",
             "agent_harness/update_notification/session.py": None}
    assert migration.choose_baseline(files) == "update-notification"
    files["agent_harness/update_notification/session.py"] = b"session"
    assert migration.choose_baseline(files) == "complete-3"
    files[init] = b'__version__ = "0.13.11"\n'
    with pytest.raises(ValueError):
        migration.choose_baseline(files)


def test_cumulative_release_rejects_overlapping_edits_and_duplicate_additions():
    assert migration.compare(b"mine\n", b"old\n", b"new\n") == ("manual", None)
    assert migration.compare(b"private\n", None, b"new\n") == ("manual", None)
    assert migration.compare(b"new\n", None, b"new\n") == ("present", b"new\n")
    assert migration.compare(None, None, b"new\n") == ("apply", b"new\n")
