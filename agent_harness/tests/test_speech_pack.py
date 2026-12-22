"""Verify the optional pack contract with small fixtures and no native dependencies."""
import hashlib
import json
from pathlib import Path
import sys
import zipfile

import pytest

from agent_harness import speech_pack as pack
from scripts import build_voice_pack as builder


@pytest.fixture
def assets(tmp_path, monkeypatch):
    root = tmp_path / "English voice"
    files = {}
    for name in [*pack.MODEL.values(), "voice_lib/sherpa_onnx/__init__.py"]:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        value = b"raise AssertionError('No import before validation')\n"
        path.write_bytes(value)
        files[name] = {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
    raw = json.dumps({"files": files}).encode()
    (root / pack.MANIFEST).write_bytes(raw)
    monkeypatch.setattr(pack, "MANIFEST_SHA256", hashlib.sha256(raw).hexdigest())
    return root


def test_empty_install_and_wrong_architecture_are_distinct(tmp_path, monkeypatch):
    with pytest.raises(pack.PackError) as error:
        pack.verify_pack(tmp_path)
    assert error.value.code == "voice_missing"
    assert str(tmp_path) not in str(error.value)
    monkeypatch.setattr(pack.sysconfig, "get_platform", lambda: "win-arm64")
    with pytest.raises(pack.PackError) as error:
        pack.check_pack(tmp_path)
    assert error.value.code == "voice_unsupported"


def test_integrity_is_independent_of_the_python_runtime(assets):
    assert pack.verify_pack(assets) == assets.resolve()
    assert not list(assets.rglob("*.pyc"))


@pytest.mark.parametrize("change", ["model", "code", "manifest", "missing", "extra", "directory", "hardlink"])
def test_tampering_blocks_import_even_if_sizes_match(assets, change, monkeypatch):
    monkeypatch.setattr(pack, "check_pack", lambda path: path)
    target = assets / pack.MODEL["encoder"]
    if change == "manifest":
        # An edited model with a correspondingly edited local digest must still fail.
        target.write_bytes(b"x")
        manifest = assets / pack.MANIFEST
        obj = json.loads(manifest.read_bytes())
        obj["files"][pack.MODEL["encoder"]] = {"bytes": 1, "sha256": hashlib.sha256(b"x").hexdigest()}
        manifest.write_text(json.dumps(obj), encoding="utf-8")
    elif change == "missing":
        target.rename(assets.parent / target.name)
    elif change == "extra":
        (assets / "voice_lib/sherpa_onnx/__init__.pyc").write_bytes(b"x")
    elif change == "directory":
        (assets / "voice_lib/sherpa_onnx/lib").mkdir()
    elif change == "hardlink":
        (assets.parent / target.name).hardlink_to(target)
    else:
        if change == "code":
            target = assets / "voice_lib/sherpa_onnx/__init__.py"
        target.write_bytes(b"x" * target.stat().st_size)
    with pytest.raises(pack.PackError) as error:
        pack.load_pack(assets)
    assert error.value.code == "voice_integrity"
    assert str(assets) not in str(error.value)


def test_reparse_point_cannot_redirect_known_content(assets, monkeypatch):
    # Simulate the Windows reparse flag, including on machines without symlink privileges.
    original = Path.lstat

    def lstat(path):
        if path == assets.resolve() / "voice_lib":
            return type("Junction", (), {"st_mode": original(path).st_mode, "st_file_attributes": 0x400})
        return original(path)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(pack.PackError) as error:
        pack.verify_pack(assets)
    assert error.value.code == "voice_integrity"


def test_preloaded_library_cannot_replace_the_pack(assets, monkeypatch):
    monkeypatch.setattr(pack, "check_pack", lambda path: path)
    monkeypatch.setitem(sys.modules, "sherpa_onnx", object())
    with pytest.raises(pack.PackError) as error:
        pack.load_pack(assets)
    assert error.value.code == "voice_integrity"


def test_builder_rejects_untrusted_source_before_creating_output(tmp_path):
    source = tmp_path / "untrusted.zip"
    source.write_bytes(b"unknown")
    with pytest.raises(ValueError, match="original"):
        builder.build(source, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_builder_includes_only_the_declared_runtime_model_and_notices(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    with zipfile.ZipFile(source, "x") as archive:
        for name in builder.RUNTIME:
            archive.writestr("voice_lib/sherpa_onnx/" + name, b"library")
        for name in pack.MODEL.values():
            archive.writestr(name, b"model")
        for name in ("notices/runtime/README.md", "notices/whisper/README.md", "candidate/unused.onnx",
                     "voice_lib/extra.py", "compare.py", "index.html"):
            archive.writestr(name, b"fixture")
    monkeypatch.setattr(builder, "SOURCE_SHA256", hashlib.sha256(source.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="pinned manifest"):
        builder.build(source, tmp_path)
    raw = builder.manifest(builder.members(source))
    monkeypatch.setattr(pack, "MANIFEST_SHA256", hashlib.sha256(raw).hexdigest())
    builder.build(source, tmp_path)
    result = tmp_path / builder.ARCHIVE
    assert result.with_suffix(".zip.sha256").read_text().split()[0] == hashlib.sha256(result.read_bytes()).hexdigest()
    with zipfile.ZipFile(result) as archive:
        assert not set(archive.namelist()) & {"candidate/unused.onnx", "voice_lib/extra.py", "compare.py", "index.html"}
        archive.extractall(tmp_path / "installed")
    assert pack.verify_pack(tmp_path / "installed") == (tmp_path / "installed").resolve()
    with pytest.raises(FileExistsError):
        builder.build(source, tmp_path)


def test_multilingual_requires_explicit_selection_and_never_mixes_models(assets, monkeypatch):
    monkeypatch.setattr(pack, "check_pack", lambda path: path)
    assert pack._verified(assets, allow_multilingual=True)[1] == pack.MODEL
    raw = (assets / pack.MANIFEST).read_bytes().replace(b"small.en-", b"small-")
    for key, name in pack.MODEL.items():
        (assets / name).rename(assets / pack.MULTILINGUAL_MODEL[key])
    (assets / pack.MANIFEST).write_bytes(raw)
    monkeypatch.setattr(pack, "MULTILINGUAL_SHA256", hashlib.sha256(raw).hexdigest())
    with pytest.raises(pack.PackError) as error:
        pack.load_pack(assets)
    assert error.value.code == "voice_selection"
    assert pack.verify_pack(assets) == assets.resolve()
    assert pack._verified(assets, allow_multilingual=True)[1] == pack.MULTILINGUAL_MODEL
    (assets / pack.MODEL["tokens"]).write_bytes(b"other pack")
    with pytest.raises(pack.PackError) as error:
        pack.load_pack(assets, allow_multilingual=True)
    assert error.value.code == "voice_integrity"


def test_multilingual_build_checks_the_pinned_revision_and_assets(tmp_path, monkeypatch):
    meta = {"id": builder.MULTILINGUAL_SOURCE, "sha": "wrong", "siblings": []}
    version = tmp_path / "version.json"
    version.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(ValueError, match="revision"):
        builder.multilingual_files(tmp_path)
    pins = {}
    for name in builder.MULTILINGUAL_FILES:
        raw = name.encode()
        (tmp_path / name).write_bytes(raw)
        pins[name] = hashlib.sha256(raw).hexdigest()
        meta["siblings"].append({"rfilename": name, "size": len(raw), "lfs": {"sha256": pins[name]}})
    monkeypatch.setattr(builder, "MULTILINGUAL_FILES", pins)
    meta["sha"] = builder.MULTILINGUAL_REVISION
    version.write_text(json.dumps(meta), encoding="utf-8")
    assert set(builder.multilingual_files(tmp_path)) == set(pack.MULTILINGUAL_MODEL.values())
    (tmp_path / "small-tokens.txt").write_bytes(b"incorrect tokens")
    with pytest.raises(ValueError, match="input mismatch"):
        builder.multilingual_files(tmp_path)
