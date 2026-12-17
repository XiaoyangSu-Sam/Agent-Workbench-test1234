import ctypes
from contextlib import nullcontext
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_harness import edge_image_ocr as ocr


def test_image_crop_excludes_every_neighbouring_pixel():
    # Negative monitor coordinates are valid. Pixel rows are top-down.
    assert ocr._dimensions(1, (-600, -200, -100, -80)) == (500, 120)
    data = ctypes.create_string_buffer(
        b"XXXX" * 5 + b"XXXXAAAABBBBXXXXXXXX" + b"XXXXCCCCDDDDXXXXXXXX" + b"XXXX" * 5)
    assert ocr._crop(ctypes.addressof(data), 5, 1, 1, 2, 2) == b"AAAABBBBCCCCDDDD"


@pytest.mark.parametrize("hwnd, rect", [
    (0, (0, 0, 100, 100)), (True, (0, 0, 100, 100)), (2**32, (0, 0, 100, 100)),
    (1, (0, 0, 100)), (1, (0, 0, 0, 100)), (1, (0, 100, 80, 80)),
    (1, (0, 0, 100, 50.1)), (1, (0, 0, 4097, 50)), (1, (0, 0, 3000, 3000)),
])
def test_invalid_image_does_not_start_a_process(monkeypatch, hwnd, rect):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ocr, "_run", lambda *_: pytest.fail("Unexpected helper"))
    assert ocr.recognize_image(hwnd, rect) == ""


@pytest.mark.parametrize("denied_hive", ["computer", "user", None])
def test_edge_screenshot_policy(monkeypatch, denied_hive):
    def policy(hive, name):
        assert name == "DisableScreenshots"
        if hive == denied_hive:
            return 1, 4
        raise FileNotFoundError

    registry = SimpleNamespace(HKEY_LOCAL_MACHINE="computer", HKEY_CURRENT_USER="user",
                               OpenKey=lambda hive, path: nullcontext(hive), QueryValueEx=policy)
    monkeypatch.setitem(sys.modules, "winreg", registry)
    assert ocr._allowed() is (denied_hive is None)
    registry.QueryValueEx = lambda *_: (_ for _ in ()).throw(PermissionError())
    assert not ocr._allowed()


def test_only_image_pixels_go_to_fixed_hidden_ocr_helper(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", "WindowsFixture")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    pixels = b"\xff\xff\xff\x00" * (60 * 24)
    results = iter([pixels, "Picture text \u00e9".encode()])

    def run(args, **kwargs):
        assert kwargs["creationflags"] == 0x08000000
        assert kwargs["check"] and kwargs["capture_output"] and 0 < kwargs["timeout"] <= 4
        assert "shell" not in kwargs
        if args[0] == sys.executable:
            assert args[1:3] == ["-I", "-B"]
            assert args[4:] == ["53", "200", "150", "260", "174"]
            assert kwargs["input"] == b""
        else:
            assert args[0].endswith("powershell.exe")
            assert args[1:] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command", ocr._WINRT]
            assert kwargs["input"] == struct.pack("<ii", 60, 24) + pixels
        return SimpleNamespace(stdout=next(results))

    monkeypatch.setattr(subprocess, "run", run)
    assert ocr.recognize_image(53, (200, 150, 260, 174)) == "Picture text \u00e9"


@pytest.mark.parametrize("fault", [
    b"", b"short", OSError(), subprocess.TimeoutExpired("fixture", 1),
    subprocess.CalledProcessError(1, "fixture", output=b"partial"),
])
def test_capture_failure_returns_no_text(monkeypatch, fault):
    monkeypatch.setattr(sys, "platform", "win32")

    def run(args, *_):
        assert args[0] == sys.executable
        if isinstance(fault, Exception):
            raise fault
        return fault

    monkeypatch.setattr(ocr, "_run", run)
    assert ocr.recognize_image(53, (100, 200, 160, 224)) == ""


def test_ocr_timeout_discards_the_result(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("SystemRoot", "WindowsFixture")

    def run(args, *_):
        if args[0] == sys.executable:
            return bytes(60 * 24 * 4)
        raise subprocess.TimeoutExpired("fixture", 4, output=b"partial text")

    monkeypatch.setattr(ocr, "_run", run)
    assert ocr.recognize_image(53, (100, 200, 160, 224)) == ""
