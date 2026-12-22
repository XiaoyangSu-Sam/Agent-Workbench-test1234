"""Isolated CPU recognizer. Length-prefixed PCM in, one JSON line per result out."""

import array
import hashlib
import json
import os
from pathlib import Path
import sys


RATE = 16_000
MAX_BYTES = RATE * 15 * 2


def limit_memory():
    """Cap this Windows process at 2 GiB of committed memory, including native allocations."""
    import ctypes as c
    from ctypes import wintypes as w

    class ExtendedLimit(c.Structure):
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, including the basic limits and IO_COUNTERS.
        _fields_ = [
            ("time_limits", c.c_int64 * 2), ("flags", w.DWORD), ("working_set", c.c_size_t * 2),
            ("process_count", w.DWORD), ("affinity", c.c_size_t), ("priority", w.DWORD),
            ("scheduling", w.DWORD), ("io", c.c_uint64 * 6), ("process_memory", c.c_size_t),
            ("job_memory", c.c_size_t), ("peak_memory", c.c_size_t * 2),
        ]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = (w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
    kernel.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
    kernel.CloseHandle.argtypes = (w.HANDLE,)
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        limits = ExtendedLimit(flags=0x100, process_memory=2 << 30)  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
        if (not kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
                or not kernel.AssignProcessToJobObject(job, w.HANDLE(-1))):
            raise c.WinError(c.get_last_error())
    finally:
        # No kill-on-close. The job stays in force while this process belongs to it.
        kernel.CloseHandle(job)


def trimmed_pcm(pcm):
    """Keep quiet word endings, but skip silence, DC offset and isolated clicks."""
    data = array.array("h", pcm)
    if sys.byteorder != "little":
        data.byteswap()
    frame = RATE // 50
    active = []
    for i in range(0, len(data), frame):
        window = data[i:i + frame]
        if max(window) - min(window) > 96:
            active.append(i)
    if len(active) < 3:
        return b""
    return data[max(0, active[0] - 6 * frame):active[-1] + 9 * frame].tobytes()


class Decoder:
    """Reuse a preview only for identical trimmed samples within this recording."""

    def __init__(self, recognizer, multilingual):
        self.recognizer = recognizer
        self.multilingual = multilingual
        self.preview = None

    def decode(self, pcm, *, final):
        clip = trimmed_pcm(pcm)
        previous, self.preview = self.preview, None
        if not clip:
            return None
        fingerprint = hashlib.sha256(clip).digest()
        if previous and previous[0] == fingerprint:
            text = previous[1]
        else:
            stream = self.recognizer.create_stream()
            if self.multilingual:
                stream.set_option("language_candidates", "en,zh")
            stream.accept_waveform(RATE, [value / 32768.0 for value in memoryview(clip).cast("h")])
            self.recognizer.decode_stream(stream)
            text = stream.result.text.strip()
        if not final:
            self.preview = fingerprint, text
        return text


def reply(**result):
    sys.stdout.buffer.write(json.dumps(result).encode("ascii") + b"\n")
    sys.stdout.buffer.flush()


def serve():
    # Python -I -S omits the work directory, site packages and user startup hooks.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from agent_harness.speech_pack import load_pack, PackError

    if sys.platform == "win32":
        try:
            limit_memory()
        except OSError:
            reply(error="voice_runtime", message="The local speech worker could not set its memory limit.")
            return
    try:
        runtime, files = load_pack(Path(sys.argv[1]), allow_multilingual=sys.argv[2:] == ["--allow-multilingual"])
        multilingual = Path(files["encoder"]).name == "small-encoder.int8.onnx"
        recognizer = runtime.OfflineRecognizer.from_whisper(
            **files, language="" if multilingual else "en", task="transcribe", provider="cpu",
            num_threads=min(4, max(1, (os.cpu_count() or 2) // 2)),
        )
    except PackError as error:
        reply(error=error.code, message=str(error))
        return
    except Exception:
        reply(error="voice_load", message="Could not load the local speech model. Check the voice pack.")
        return
    decoder = Decoder(recognizer, multilingual)
    reply(ready=True, languages="en,zh" if multilingual else "en")
    source = sys.stdin.buffer
    while header := source.read(5):
        size = int.from_bytes(header[:4], "little")
        if len(header) != 5 or header[4] > 1 or not 0 < size <= MAX_BYTES or size % 2:
            return
        data = source.read(size)
        if len(data) != size:
            return
        reply(text=decoder.decode(data, final=bool(header[4])))
        del data


if __name__ == "__main__":
    serve()
