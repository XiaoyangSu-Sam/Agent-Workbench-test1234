"""Local speech API tests use disposable chats and a stub recognizer, never a microphone."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
import uuid

import pytest
from fastapi.testclient import TestClient

from agent_harness import voice
from agent_harness.server import create_app
from agent_harness.voice_worker import Decoder, trimmed_pcm


ORIGIN = "http://127.0.0.1"
PREPARE = "/api/voice/prepare"
DECODE = "/api/voice/decode"
CANCEL = "/api/voice/cancel"
FINAL = {"Content-Type": "application/octet-stream", "X-Voice-Final": "1"}
PCM = b"\x00\x04\x00\xfc" * 800


@pytest.fixture
def client(settings, monkeypatch):
    monkeypatch.delenv("AGENT_LAB_VOICE_PACK", raising=False)
    app = create_app(settings.root)
    with TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 49499)) as browser:
        browser.headers.update({"Origin": ORIGIN, "X-Harness-Token": app.state.token,
                                "X-Bat-Workspace-Revision": app.state.settings.workspace_revision,
                                "X-Voice-Session": "new", "X-Voice-Id": str(uuid.uuid4())})
        yield browser


@pytest.fixture
def recognizer(monkeypatch):
    class Stub:
        languages = "en"
        loads = 0
        lengths = []
        closed = threading.Event()

        async def prepare(self):
            self.loads += 1

        async def decode(self, pcm, *, final):
            self.lengths.append(len(pcm))
            return "Do not edit." if trimmed_pcm(pcm) else None

        async def close(self):
            self.closed.set()

    worker = Stub()
    monkeypatch.setattr(voice, "VoiceWorker", lambda pack, explicit: worker)
    return worker


def code(response):
    return response.json()["error"]["code"]


def test_model_missing_does_not_block_startup_or_expose_paths(client, settings):
    assert client.get("/health").status_code == 200
    response = client.post(PREPARE)
    assert code(response) in {"voice_missing", "voice_unsupported"}
    assert str(settings.root) not in response.text
    assert client.post("/api/sessions", json={}).status_code == 200


def test_local_origin_token_revision_and_capture_id_are_required(recognizer, client):
    for header in ("Origin", "X-Harness-Token", "X-Bat-Workspace-Revision", "X-Voice-Session", "X-Voice-Id"):
        original = client.headers.pop(header)
        assert client.post(PREPARE).status_code in {400, 403}
        client.headers[header] = original
    assert client.post(PREPARE, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(PREPARE, headers={"Host": "example.invalid"}).status_code == 403
    assert client.post(PREPARE, headers={"X-Bat-Workspace-Revision": "stale"}).status_code == 409
    assert client.post(PREPARE, headers={"X-Voice-Session": "a" * 32}).status_code == 404
    assert code(client.post(DECODE, content=PCM, headers=FINAL)) == "voice_cancelled"
    assert recognizer.loads == 0


def test_preview_and_final_are_private_and_bound_to_one_chat(recognizer, client, settings):
    store = client.app.state.store
    chat = store.create_session()["id"]
    other = store.create_session()["id"]
    client.headers["X-Voice-Session"] = chat
    assert client.post(PREPARE).json() == {"ready": True, "languages": "en"}
    for wrong in ({"X-Voice-Id": str(uuid.uuid4())}, {"X-Voice-Session": other}):
        assert code(client.post(PREPARE, headers=wrong)) == "voice_busy"
        assert code(client.post(DECODE, content=PCM, headers=FINAL | wrong)) == "voice_cancelled"
        client.post(CANCEL, headers=wrong)
    for flag in ("0", "1"):
        raw = PCM if flag == "0" else PCM * 150
        response = client.post(DECODE, content=raw, headers=FINAL | {"X-Voice-Final": flag})
        assert response.json() == {"text": "Do not edit."}
        assert response.headers["cache-control"] == "no-store"
    assert recognizer.lengths == [3200, 480000]
    assert code(client.post(DECODE, content=PCM, headers=FINAL)) == "voice_cancelled"
    assert not store.session(chat)["messages"] and not store.runs(chat)
    assert not store.session(other)["messages"] and not list(settings.workspace.iterdir())


@pytest.mark.parametrize("size,headers", [
    (480002, {}), (479999, {}), (0, {}), (4, {"Content-Type": "audio/webm"}),
    (4, {"Content-Encoding": "gzip"}), (4, {"X-Voice-Final": "yes"}),
    (4, {"Content-Length": "2"}), (4, {"Content-Length": "8"}),
])
def test_format_and_length_rejected_before_decode(recognizer, client, size, headers):
    assert client.post(PREPARE).status_code == 200
    assert code(client.post(DECODE, content=bytes(size), headers=FINAL | headers)) == "voice_format"
    assert not recognizer.lengths


def test_silence_and_very_short_clips_never_become_words(recognizer, client):
    assert not trimmed_pcm(bytes(16000))
    assert not trimmed_pcm(b"\xff\x3f" * 16000)
    assert not trimmed_pcm(bytes(16000) + b"\xfe\x7f" + bytes(16000))
    assert trimmed_pcm(PCM) == PCM
    client.post(PREPARE)
    assert client.post(DECODE, content=bytes(16000), headers=FINAL | {"X-Voice-Final": "0"}).json() == {"text": ""}
    assert code(client.post(DECODE, content=PCM[:2], headers=FINAL)) == "voice_silence"
    assert client.get("/api/sessions").json() == []


def test_workspace_and_active_task_gate(recognizer, client, settings):
    store = client.app.state.store
    client.headers["X-Voice-Session"] = store.create_session(workspace=str(settings.root / "other"))["id"]
    assert code(client.post(PREPARE)) == "session_workspace"
    chat = store.create_session()["id"]
    client.headers["X-Voice-Session"] = chat
    assert client.post(PREPARE).status_code == 200
    run = store.create_run(chat, "demo")
    assert code(client.post(DECODE, content=PCM, headers=FINAL)) == "voice_busy"
    for status in ("awaiting_approval", "needs_input"):
        store.status(run, status)
        assert code(client.post(PREPARE)) == "voice_busy"
    assert not recognizer.lengths


def test_drop_result_if_chat_changed_during_decode(recognizer, client, monkeypatch):
    store = client.app.state.store
    chat = store.create_session()["id"]
    client.headers["X-Voice-Session"] = chat

    async def changes(pcm, *, final):
        store.status(store.create_run(chat, "demo"), "completed")
        return "Private fixture"

    monkeypatch.setattr(recognizer, "decode", changes)
    client.post(PREPARE)
    result = client.post(DECODE, content=PCM, headers=FINAL)
    assert code(result) == "voice_cancelled"
    assert "Private fixture" not in result.text


def test_no_queue_and_cancel_while_decoding(recognizer, client, monkeypatch):
    entered = threading.Event()

    async def blocked(pcm, *, final):
        entered.set()
        await asyncio.sleep(10)

    monkeypatch.setattr(recognizer, "decode", blocked)
    client.post(PREPARE)
    with ThreadPoolExecutor(max_workers=1) as pool:
        request = pool.submit(client.post, DECODE, content=PCM, headers=FINAL)
        assert entered.wait(3)
        assert client.get("/health").status_code == 200
        assert code(client.post(DECODE, content=PCM, headers=FINAL)) == "voice_busy"
        assert client.post(CANCEL).json() == {"cancelled": True}
        assert code(request.result(timeout=3)) == "voice_cancelled"
    assert recognizer.closed.is_set()
    assert client.post(PREPARE).status_code == 200


def test_timeout_and_idle_unload(recognizer, client, monkeypatch):
    async def blocked(pcm, *, final):
        await asyncio.sleep(10)

    monkeypatch.setattr(recognizer, "decode", blocked)
    monkeypatch.setattr(voice, "TIMEOUT", .15)
    client.post(PREPARE)
    assert code(client.post(DECODE, content=PCM, headers=FINAL)) == "voice_timeout"
    assert recognizer.closed.is_set()
    recognizer.closed.clear()
    monkeypatch.setattr(voice, "IDLE_SECONDS", .05)
    assert client.post(PREPARE).status_code == 200
    assert recognizer.closed.wait(3)
    assert code(client.post(DECODE, content=PCM, headers=FINAL)) == "voice_cancelled"


@pytest.mark.parametrize("multilingual", [False, True])
def test_only_identical_preview_is_reused_within_a_recording(multilingual):
    from types import SimpleNamespace

    options = []

    class Model:
        calls = 0

        def create_stream(self):
            return SimpleNamespace(set_option=lambda *args: options.append(args),
                                   accept_waveform=lambda rate, data: None)

        def decode_stream(self, stream):
            self.calls += 1
            stream.result = SimpleNamespace(text=str(self.calls))

    model = Model()
    decoder = Decoder(model, multilingual)
    speech = PCM + bytes(7200)
    assert decoder.decode(speech, final=False) == "1"
    assert decoder.decode(speech + bytes(9600), final=True) == "1"
    assert decoder.preview is None
    assert decoder.decode(speech, final=False) == "2"
    assert decoder.decode(speech + PCM, final=True) == "3"
    assert decoder.preview is None
    assert options == ([("language_candidates", "en,zh")] * 3 if multilingual else [])


def test_prepare_reports_selected_pack_without_returning_local_paths(recognizer, client):
    recognizer.languages = "en,zh"
    assert client.post(PREPARE).json() == {"ready": True, "languages": "en,zh"}
