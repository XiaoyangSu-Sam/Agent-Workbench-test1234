"""Offline dictation assets. Only the isolated speech worker imports native code."""
import hashlib
import json
from pathlib import Path
import stat
import sys
import sysconfig

MANIFEST = "VOICE-PACK.json"
MANIFEST_SHA256 = "19ec05b1cb8de274902dae7b07248593215d114cffaf13220d3c5059e93943f4"
MULTILINGUAL_SHA256 = "11a93f6d462d08880921aa1a9d962e582ad77c82cda5ac05a45cad2c0bc23b7c"
MODEL = {
    "encoder": "whisper/small.en-encoder.int8.onnx",
    "decoder": "whisper/small.en-decoder.int8.onnx",
    "tokens": "whisper/small.en-tokens.txt",
}
MULTILINGUAL_MODEL = {key: path.replace("small.en-", "small-") for key, path in MODEL.items()}


class PackError(RuntimeError):
    """A stage-specific failure safe to display outside the worker."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _invalid():
    return PackError("voice_integrity", "Voice pack verification failed. Check the complete voice pack.")


def _inspect(path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise _invalid()
    return info


def _root(path):
    root = Path(path).absolute()
    try:
        if root.as_posix().startswith("//") or not stat.S_ISDIR(_inspect(root).st_mode):
            raise _invalid()
        if not stat.S_ISREG(_inspect(root / MANIFEST).st_mode):
            raise _invalid()
        return root.resolve(strict=True)
    except FileNotFoundError:
        raise PackError("voice_missing", "Install the optional voice pack to use dictation.") from None
    except OSError:
        raise _invalid() from None


def check_pack(path):
    """Cheap readiness check. No network, model read or native import."""
    if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 12)
            or sysconfig.get_platform() != "win-amd64"):
        raise PackError("voice_unsupported", "Dictation requires 64-bit CPython 3.12 on Windows x64.")
    return _root(path)


def _verified(path, *, allow_multilingual):
    """Verify the exact inventory against a release digest independent of the asset folder."""
    root = _root(path)
    try:
        with (root / MANIFEST).open("rb") as stream:
            raw = stream.read(65536)
        digest = hashlib.sha256(raw).hexdigest()
        if digest == MULTILINGUAL_SHA256 and not allow_multilingual:
            raise PackError("voice_selection", "Select the multilingual pack explicitly with AGENT_LAB_VOICE_PACK.")
        if len(raw) == 65536 or digest not in (MANIFEST_SHA256, MULTILINGUAL_SHA256):
            raise _invalid()
        # Trust filenames only after authenticating the entire release manifest.
        expected = json.loads(raw)["files"]
        directories = {parent.as_posix() for name in expected for parent in Path(name).parents}
        pending = [root]
        while pending:
            for item in pending.pop().iterdir():
                info = _inspect(item)
                name = item.relative_to(root).as_posix()
                if stat.S_ISDIR(info.st_mode) and name in directories:
                    pending.append(item)
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise _invalid()
                if name == MANIFEST:
                    continue
                wanted = expected.pop(name, None)
                if not wanted or info.st_size != wanted["bytes"]:
                    raise _invalid()
                with item.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != wanted["sha256"]:
                        raise _invalid()
        if expected:
            raise _invalid()
    except OSError:
        raise _invalid() from None
    return root, MULTILINGUAL_MODEL if digest == MULTILINGUAL_SHA256 else MODEL


def verify_pack(path):
    """Check either pack without loading it or changing the active model."""
    return _verified(path, allow_multilingual=True)[0]


def load_pack(path, *, allow_multilingual=False):
    """Return the verified Python binding and Whisper filenames inside a fresh worker."""
    root, model = _verified(check_pack(path), allow_multilingual=allow_multilingual)
    lib = root / "voice_lib"
    if any(key == "sherpa_onnx" or key.startswith("sherpa_onnx.") for key in sys.modules):
        raise _invalid()
    # Keep the immutable asset tree free of bytecode across worker restarts.
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(lib))
    try:
        import sherpa_onnx as runtime

        native = runtime.lib._sherpa_onnx
        if (runtime.__version__ != "2.0.4" or runtime.version != "2.0.4"
                or any(not Path(m.__file__).resolve().is_relative_to(lib) for m in (runtime, native))):
            raise _invalid()
    except PackError:
        raise
    except Exception:
        raise PackError("voice_runtime", "The local speech libraries could not load. Check device support.") from None
    finally:
        sys.path.pop(0)
        sys.dont_write_bytecode = previous
    return runtime, {key: str(root / name) for key, name in model.items()}
