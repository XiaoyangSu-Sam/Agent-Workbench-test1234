"""Build or verify a single-model voice pack using local inputs only.

Build:  python scripts/build_voice_pack.py Agent-Lab-Voice-Whisper.zip --output dist
Alternate: append --multilingual path/to/small (the two pinned INT8 files,
tokens and version.json from the pinned Hugging Face revision API with ?blobs=true).
Verify: python scripts/build_voice_pack.py --verify path/to/small.en-v1

The build input is the pinned public agent-lab-voice-whisper-1 archive.
Only the maintainer needs it. End users extract the new ZIP as-is.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_harness import speech_pack

SOURCE_SHA256 = "eebc375d76ebd2a217d5fcf42d18361b258bf06c7c9ca28243e81aea6d295b5d"
ARCHIVE = "Agent-Lab-Voice-English-v1-win-x64-cp312.zip"
MULTILINGUAL_ARCHIVE = "Agent-Lab-Voice-English-Chinese-v1-win-x64-cp312.zip"
EN_REVISION = "d9533f69affd85061aee349af7fea5cb2996dbbe"
MULTILINGUAL_REVISION = "8f3c18b358db4d1f2fc1eae49d75cd20989e4309"
MULTILINGUAL_SOURCE = "csukuangfj/sherpa-onnx-whisper-small"
MULTILINGUAL_FILES = {
    "small-decoder.int8.onnx": "acad50b5c782696e91b55914cc5ab4f756f1532f76e22aa6fc615f39fb69a8ee",
    "small-encoder.int8.onnx": "4cbe7b22fa9026b843b60a68640c747de05bafb1a11b57edc0e66c232d9f33a9",
    "small-tokens.txt": "b34b360dbb493e781e479794586d661700670d65564001f23024971d1f2fa126",
}
RUNTIME = (
    "__init__.py", "display.py", "keyword_spotter.py", "offline_recognizer.py",
    "online_recognizer.py", "utils.py", "lib/_sherpa_onnx.cp312-win_amd64.pyd",
    "lib/onnxruntime.dll", "lib/sherpa-onnx-c-api.dll", "lib/sherpa-onnx-cxx-api.dll",
)
README = b"""Agent Lab | English voice pack v1

Optional local dictation for Windows x64 and 64-bit CPython 3.12.
Use only where microphone access, native libraries and the model are approved.
Before extraction, compare the ZIP's SHA-256 with the trusted release checksum.

1. Extract the ZIP to a fresh .harness/voice/small.en-v1 directory under the
   Agent Lab installation. VOICE-PACK.json goes directly in that directory.
   Alternatively set AGENT_LAB_VOICE_PACK to the absolute path of a dedicated,
   trusted local folder with that manifest outside the task workspace.
2. Restart Agent Lab with your approved interpreter. Click the microphone
   in ordinary chat to load the model locally. Allow access if permitted.
   No pip install, separate app, network model download or GPU is required.
3. Stop recording and review the draft before sending. Check names, numbers
   and negation. Keyboard input remains available without the pack.

Keep these files together and unchanged. Agent Lab checks the manifest and
all files before loading native code. If verification fails, use a clean
copy or contact your administrator. Do not bypass endpoint protections.
This ZIP contains speech assets only. Keep it out of the app update folder.
See notices/runtime/README.md and notices/whisper/README.md for sources,
versions, upstream hashes and licenses.
"""
MULTILINGUAL_README = b"""Agent Lab | English and Chinese voice pack v1

Optional local dictation for Windows x64 and 64-bit CPython 3.12.
This pack contains one multilingual Whisper small INT8 model. Use only
where microphone access, native libraries and the model are approved.
Before extraction, compare the ZIP's SHA-256 with the trusted release checksum.

1. Extract into a new trusted local folder outside the task workspace.
   Keep the English pack separate. Leave .harness/voice/small.en-v1 for
   the default English pack only.
2. Set AGENT_LAB_VOICE_PACK to the absolute path of the extracted directory
   containing VOICE-PACK.json and restart Agent Lab with the approved Python.
3. Click the microphone in ordinary chat. Speak in one language per recording.
   Stop and check the draft carefully, especially names, numbers and negation.
   Mixed-language recognition can be unreliable. Send the reviewed text by hand.

Only the selected pack loads. If unavailable, use the keyboard. To switch
back, clear the setting and restart with the default English pack installed.
No pip install, separate app, network model download or GPU is required.
Keep these files together and unchanged. Agent Lab verifies each file before
loading native code. Do not bypass endpoint protections. This ZIP contains
speech assets only. Keep it out of the app update folder.
See notices/runtime/README.md and notices/whisper/README.md for sources,
versions, upstream hashes and licenses.
"""


def multilingual_files(directory):
    metadata = json.loads((directory / "version.json").read_bytes())
    if metadata.get("id") != MULTILINGUAL_SOURCE or metadata.get("sha") != MULTILINGUAL_REVISION:
        raise ValueError("Expected the pinned Whisper small revision metadata.")
    entries = {item["rfilename"]: item for item in metadata["siblings"]}
    files = {}
    for name, digest in MULTILINGUAL_FILES.items():
        data = (directory / name).read_bytes()
        entry = entries.get(name, {})
        if (hashlib.sha256(data).hexdigest() != digest or entry.get("size") != len(data)
                or (name.endswith(".onnx") and entry.get("lfs", {}).get("sha256") != digest)):
            raise ValueError("Pinned Whisper small input mismatch: " + name)
        files["whisper/" + name] = data
    return files


def multilingual_notice(original):
    # Preserve the licenses and attribution. The conversion and tokenizer differ.
    text = original.decode().split("## SHA-256 checksums")[0]
    text = text.replace(EN_REVISION, MULTILINGUAL_REVISION).replace("small.en", "small")
    text = text.replace("gpt2.tiktoken", "multilingual.tiktoken").replace("English-only", "multilingual")
    hashes = "".join(f"{digest}  {name}\n" for name, digest in MULTILINGUAL_FILES.items())
    return (text + "## SHA-256 checksums\n\n```text\n" + hashes + "```\n").encode()


def members(source, multilingual=None):
    with source.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SOURCE_SHA256:
            raise ValueError("Expected the original agent-lab-voice-whisper-1 ZIP.")
        with zipfile.ZipFile(stream) as archive:
            names = ["voice_lib/sherpa_onnx/" + name for name in RUNTIME]
            if multilingual is None:
                names.extend(speech_pack.MODEL.values())
            names.extend(n for n in archive.namelist() if n.startswith(("notices/runtime/", "notices/whisper/")))
            files = {name: archive.read(name) for name in names}
    title = b"Agent Lab English voice pack"
    if multilingual is not None:
        files.update(multilingual_files(multilingual))
        path = "notices/whisper/README.md"
        files[path] = multilingual_notice(files[path])
        title = b"Agent Lab English and Chinese voice pack"
    files["README.txt"] = README if multilingual is None else MULTILINGUAL_README
    path = "notices/runtime/README.md"
    files[path] = files[path].replace(b"Agent Lab Voice Compare", title).replace(
        b"the unchanged package files", b"a subset of unchanged runtime files")
    return files


def manifest(files, *, multilingual=False):
    source = MULTILINGUAL_SOURCE if multilingual else MULTILINGUAL_SOURCE + ".en"
    revision = MULTILINGUAL_REVISION if multilingual else EN_REVISION
    data = {
        "format": "agent-lab-voice-v1",
        "model": "Whisper small INT8" if multilingual else "Whisper small.en INT8",
        "source": f"https://huggingface.co/{source}/tree/{revision}",
        "runtime": {"sherpa-onnx": "2.0.4", "sherpa-onnx-core": "2.0.4", "onnxruntime": "1.28.2"},
        "platform": "cp312-win_amd64",
        "files": {key: {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
                  for key, value in files.items()},
    }
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def build(source, output, multilingual=None):
    files = members(source, multilingual)
    alternate = multilingual is not None
    archive_name = MULTILINGUAL_ARCHIVE if alternate else ARCHIVE
    raw = manifest(files, multilingual=alternate)
    required = speech_pack.MULTILINGUAL_SHA256 if alternate else speech_pack.MANIFEST_SHA256
    if hashlib.sha256(raw).hexdigest() != required:
        raise ValueError("Pack content does not match the application's pinned manifest.")
    files[speech_pack.MANIFEST] = raw
    output.mkdir(parents=True, exist_ok=True)
    target = output / archive_name
    checksum = output / (archive_name + ".sha256")
    if checksum.exists():
        raise FileExistsError(checksum)
    with zipfile.ZipFile(target, "x") as archive:
        for name, data in sorted(files.items()):
            member = zipfile.ZipInfo(name)
            member.create_system = 0
            archive.writestr(member, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=2)
    with target.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with checksum.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(f"{digest}  {archive_name}\n")
    print(f"{digest}  {archive_name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify", type=Path)
    parser.add_argument("--multilingual", type=Path, help="Local Whisper small INT8 files and version.json")
    args = parser.parse_args()
    if args.verify and not args.source and not args.output and not args.multilingual:
        speech_pack.verify_pack(args.verify)
        print("Verified the voice pack inventory and hashes. Runtime compatibility was not tested.")
    elif args.output and args.source and not args.verify:
        build(args.source, args.output, args.multilingual)
    else:
        parser.error("Supply the original ZIP and --output directory or just --verify directory.")


if __name__ == "__main__":
    try:
        main()
    except (speech_pack.PackError, ValueError) as error:
        raise SystemExit(str(error)) from None
