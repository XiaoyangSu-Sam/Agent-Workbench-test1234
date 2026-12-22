"""Single-user, local dictation. No conversations, model calls or drafts are written here."""

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from .errors import HarnessError
from .voice_worker import MAX_BYTES


LOAD_TIMEOUT = 30
TIMEOUT = 15
IDLE_SECONDS = 45
WORKER = Path(__file__).with_name("voice_worker.py").resolve()


class VoiceWorker:
    """Only one in-memory clip can be in flight. A cancelled process is never reused."""

    def __init__(self, pack, *, explicit=False):
        self.pack = Path(pack)
        self.options = ("--allow-multilingual",) if explicit else ()
        self.languages = "en"
        self.process = None

    async def prepare(self):
        if not self.pack.is_absolute():
            raise HarnessError("voice_missing", "Set AGENT_LAB_VOICE_PACK to an absolute folder path.", "voice")
        if self.process and self.process.returncode is None:
            return
        # No chat credentials, inherited Python paths or task workspace on the import path.
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE"}}
        # The Windows venv launcher starts a second PID. Run its actual interpreter
        # so that killing a timed-out worker also stops the native decoder.
        python = sys.executable
        if os.name == "nt" and sys.prefix != sys.base_prefix:
            python = getattr(sys, "_base_executable", None) or python
        self.process = await asyncio.create_subprocess_exec(
            python, "-I", "-S", "-B", str(WORKER), str(self.pack), *self.options,
            cwd=WORKER.parent, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, limit=16_384,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        metadata = await self._read()
        self.languages = metadata.get("languages")
        if metadata.get("ready") is not True or self.languages not in {"en", "en,zh"}:
            raise ValueError("Invalid voice worker response")

    async def _read(self):
        result = json.loads(await self.process.stdout.readline())
        if not isinstance(result, dict):
            raise ValueError("Invalid voice worker response")
        if result.get("error"):
            raise HarnessError(result["error"], result["message"], "voice")
        return result

    async def decode(self, pcm, *, final=True):
        stream = self.process.stdin
        stream.write(len(pcm).to_bytes(4, "little") + bytes([final]))
        stream.write(pcm)
        await stream.drain()
        return (await self._read())["text"]

    async def close(self):
        process, self.process = self.process, None
        if process:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            process.stdin.close()
            await process.wait()


async def _read_pcm(request):
    headers = request.headers
    length = headers.get("content-length", "")
    if (headers.get("content-type") != "application/octet-stream" or "content-encoding" in headers
            or not re.fullmatch(r"[0-9]{1,6}", length) or not 0 < int(length) <= MAX_BYTES or int(length) % 2
            or headers.get("x-voice-final") not in ("0", "1")):
        raise HarnessError("voice_format", "Use up to 15 seconds of 16 kHz mono PCM16 audio.", "voice")
    pcm = bytearray()
    async for part in request.stream():
        if len(pcm) + len(part) > int(length):
            raise HarnessError("voice_format", "The recording exceeds the declared length.", "voice")
        pcm.extend(part)
    if len(pcm) != int(length):
        raise HarnessError("voice_format", "The recording is incomplete. Try recording again.", "voice")
    return pcm


async def _disconnect(request, operation):
    while (await request.receive())["type"] != "http.disconnect":
        pass
    operation.cancel()


class Dictation:
    def __init__(self, manager):
        self.manager = manager
        default = manager.settings.state_dir / "voice" / "small.en-v1"
        selected = os.environ.get("AGENT_LAB_VOICE_PACK")
        self.worker = VoiceWorker(selected or default, explicit=bool(selected))
        self.owner = self.context = self.active = self.idle = None

    def _context(self, session):
        if session == "new":
            return self.manager.settings.workspace_revision, None, None
        if self.manager.session_busy(session):
            raise HarnessError("voice_busy", "Wait for the active task before using the microphone.", "voice")
        latest = self.manager.store.latest_run(session)
        if latest and latest["status"] == "needs_input":
            raise HarnessError("voice_busy", "Answer the open question before using the microphone.", "voice")
        scope = self.manager.store.session_scope(session)
        return self.manager.settings.workspace_revision, scope["role_id"], latest and latest["id"]

    async def _expire(self):
        await asyncio.sleep(IDLE_SECONDS)
        self.owner = self.context = self.idle = None
        await self.worker.close()

    async def close(self):
        self.owner = self.context = None
        if self.idle:
            self.idle.cancel()
            self.idle = None
        if self.active:
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)
        else:
            await self.worker.close()

    async def _perform(self, request, session, prepare):
        current = self._context(session)
        if prepare:
            self.context = current
        elif current != self.context:
            raise HarnessError("voice_cancelled", "The conversation changed. Record again.", "voice")
        pcm = None if prepare else await _read_pcm(request)
        watch = asyncio.create_task(_disconnect(request, asyncio.current_task()))
        try:
            if prepare:
                await self.worker.prepare()
                result = {"ready": True, "languages": self.worker.languages}
            else:
                text = await self.worker.decode(pcm, final=request.headers["x-voice-final"] == "1")
                result = {"text": text}
            if self._context(session) != current:
                raise HarnessError("voice_cancelled", "The conversation changed. Record again.", "voice")
            return result
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)

    async def run(self, request, action, owner):
        if action == "cancel":
            if self.owner == owner:
                await self.close()
            return {"cancelled": True}
        prepare = action == "prepare"
        if self.active or (prepare and self.owner):
            raise HarnessError("voice_busy", "Another recording is in progress. Finish it first.", "voice")
        if not prepare and self.owner != owner:
            raise HarnessError("voice_cancelled", "The recording expired or was cancelled. Record again.", "voice")
        if self.idle:
            self.idle.cancel()
            self.idle = None
        self.owner = owner
        self.active = asyncio.create_task(self._perform(request, owner[1], prepare))
        try:
            async with asyncio.timeout(LOAD_TIMEOUT if prepare else TIMEOUT):
                result = await self.active
            self.idle = asyncio.create_task(self._expire())
            if not prepare:
                text = result["text"]
                if request.headers["x-voice-final"] == "1":
                    self.owner = self.context = None
                    if text is None:
                        raise HarnessError("voice_silence", "No speech detected. Check your microphone and try again.", "voice")
                    if not text:
                        raise HarnessError("voice_empty", "No words recognized. Try again or type your message.", "voice")
                return {"text": text or ""}
            return result
        except TimeoutError:
            message = ("Loading local speech timed out. Try again when the computer is less busy." if prepare
                       else "Local dictation timed out. Try a shorter recording.")
            raise HarnessError("voice_timeout", message, "voice") from None
        except (asyncio.CancelledError, ClientDisconnect):
            raise HarnessError("voice_cancelled", "Recording cancelled.", "voice") from None
        except (OSError, ValueError, NotImplementedError):
            raise HarnessError("voice_load" if prepare else "voice_decode",
                               "Local dictation stopped. Check the speech runtime or type your message.", "voice") from None
        finally:
            if not self.idle:
                self.owner = self.context = None
                await self.worker.close()
            self.active = None


def register_voice_routes(app, manager):
    service = Dictation(manager)

    @app.post("/api/voice/{action}")
    async def voice(action: str, request: Request):
        # The application's host, token and workspace checks run first. Require an
        # actual local peer, browser origin and revision even if a header is absent.
        headers = request.headers
        if (not request.client or request.client.host not in {"127.0.0.1", "::1"}
                or headers.get("origin") != f"{request.url.scheme}://{headers.get('host')}"
                or headers.get("x-bat-workspace-revision") != manager.settings.workspace_revision):
            return JSONResponse({"error": {"code": "voice_origin", "message": "Reopen the local workbench."}},
                                status_code=403)
        key, session = headers.get("x-voice-id", ""), headers.get("x-voice-session", "")
        if (action not in {"prepare", "decode", "cancel"}
                or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", key)
                or not re.fullmatch(r"new|[a-f0-9]{32}", session)):
            raise HarnessError("voice_invalid", "Invalid recording. Start a new recording.", "voice")
        return await service.run(request, action, (key, session, manager.settings.workspace_revision))

    return service
