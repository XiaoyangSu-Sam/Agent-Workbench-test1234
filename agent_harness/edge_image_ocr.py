"""Optional offline OCR for a fully visible image in the approved Edge document."""
import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import subprocess
import sys


# Use inbox Windows PowerShell's WinRT projection. Only the cropped pixels go
# through stdin. The script is fixed and never contains page text or images.
_WINRT = r"""
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$engine = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { exit 1 }
$reader = [IO.BinaryReader]::new([Console]::OpenStandardInput())
$w, $h = $reader.ReadInt32(), $reader.ReadInt32()
$pixels = $reader.ReadBytes($w * $h * 4)
if ($pixels.Length -ne $w * $h * 4) { exit 1 }
$buffer = [Runtime.InteropServices.WindowsRuntime.WindowsRuntimeBufferExtensions]::AsBuffer($pixels)
$bitmap = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]::CreateCopyFromBuffer(
    $buffer, [Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, $w, $h, [Windows.Graphics.Imaging.BitmapAlphaMode]::Ignore)
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$task = $asTask.MakeGenericMethod([Windows.Media.Ocr.OcrResult]).Invoke($null, @($engine.RecognizeAsync($bitmap)))
$result = $task.GetAwaiter().GetResult()
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::Write($result.Text)
"""


def _allowed():
    import winreg

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Policies\Microsoft\Edge") as key:
                if winreg.QueryValueEx(key, "DisableScreenshots")[0] != 0:
                    return False
        except FileNotFoundError:
            continue
        except OSError:
            return False
    return True


def _dimensions(hwnd, rect):
    if type(hwnd) is not int or not 0 < hwnd <= 0xFFFFFFFF or not isinstance(rect, tuple) or len(rect) != 4:
        return None
    if not all(type(n) is int and -(2**31) <= n < 2**31 for n in rect):
        return None
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if 16 <= width <= 4096 and 16 <= height <= 4096 and width * height <= 4_000_000:
        return width, height


def _window(hwnd, rect):
    """Require an unprotected Edge window and an image inside its client area."""
    user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
    name, pid, affinity = ctypes.create_unicode_buffer(64), w.DWORD(), w.DWORD()
    handle = w.HWND(hwnd)
    if (not user.IsWindowVisible(handle) or user.IsIconic(handle)
            or not user.GetClassNameW(handle, name, len(name)) or name.value != "Chrome_WidgetWin_1"
            or not user.GetWindowDisplayAffinity(handle, ctypes.byref(affinity)) or affinity.value
            or not user.GetWindowThreadProcessId(handle, ctypes.byref(pid))):
        return None
    kernel.OpenProcess.restype = w.HANDLE
    process = kernel.OpenProcess(0x1000, False, pid)
    if not process:
        return None
    try:
        path = ctypes.create_unicode_buffer(4096)
        if (not kernel.QueryFullProcessImageNameW(w.HANDLE(process), 0, path, ctypes.byref(w.DWORD(len(path))))
                or Path(path.value).name.casefold() != "msedge.exe"):
            return None
    finally:
        kernel.CloseHandle(w.HANDLE(process))
    origin, client = w.POINT(), w.RECT()
    if not user.GetClientRect(handle, ctypes.byref(client)) or not user.ClientToScreen(handle, ctypes.byref(origin)):
        return None
    left, top, right, bottom = rect
    if (origin.x <= left < right <= origin.x + client.right and
            origin.y <= top < bottom <= origin.y + client.bottom):
        return pid.value, origin.x, origin.y, client.right, client.bottom


def _capture(hwnd, rect, owner_pid=None):
    """Run in a short-lived helper because PrintWindow can block indefinitely."""
    dimensions = _dimensions(hwnd, rect)
    user, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    if not dimensions or not _allowed() or not user.SetThreadDpiAwarenessContext(w.HANDLE(-4)):
        return b""
    window = _window(hwnd, rect)
    if not window or (owner_pid is not None and window[0] != owner_pid):
        return b""
    _, x, y, width, height = window
    if width * height > 16_000_000:
        return b""
    # PrintWindow may ignore the destination's viewport and clipping region.
    # Render only this HWND's client into a private top-down BGRA bitmap and
    # copy out the approved rectangle explicitly. Never read a display DC.
    header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    gdi.CreateCompatibleDC.restype = w.HDC
    gdi.CreateDIBSection.restype = w.HBITMAP
    gdi.SelectObject.restype = w.HGDIOBJ
    dc = w.HDC(gdi.CreateCompatibleDC(None))
    if not dc:
        return b""
    pixels, bitmap, previous = ctypes.c_void_p(), None, None
    try:
        bitmap = w.HBITMAP(gdi.CreateDIBSection(dc, header, 0, ctypes.byref(pixels), None, 0))
        if not bitmap or not pixels:
            return b""
        previous = w.HGDIOBJ(gdi.SelectObject(dc, bitmap))
        if not previous:
            return b""
        flags = 0x01 | 0x02  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
        if (not user.PrintWindow(w.HWND(hwnd), dc, flags) or not gdi.GdiFlush()
                or window != _window(hwnd, rect) or not _allowed()):
            return b""
        return _crop(pixels.value, width, rect[0] - x, rect[1] - y, *dimensions)
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


def _crop(address, stride, x, y, width, height):
    return b"".join(ctypes.string_at(address + 4 * (row * stride + x), 4 * width)
                    for row in range(y, y + height))


def _run(argv, payload, timeout):
    return subprocess.run(argv, input=payload, capture_output=True, check=True,
                          creationflags=subprocess.CREATE_NO_WINDOW, timeout=timeout).stdout


def _ocr(width, height, pixels):
    if len(pixels) != width * height * 4:
        return ""
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    args = [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _WINRT]
    return _run(args, struct.pack("<ii", width, height) + pixels, 4).decode("utf-8").strip()


def recognize_image(hwnd: int, rect: tuple[int, int, int, int]) -> str:
    """Caller verifies the active document and static image bounds before and after capture."""
    dimensions = _dimensions(hwnd, rect)
    if not dimensions or sys.platform != "win32":
        return ""
    try:
        args = [sys.executable, "-I", "-B", __file__, str(hwnd), *map(str, rect)]
        return _ocr(*dimensions, _run(args, b"", 1.5))
    except (KeyError, OSError, subprocess.SubprocessError, ValueError):
        return ""


if __name__ == "__main__":
    sys.stdout.buffer.write(_capture(int(sys.argv[1]), tuple(map(int, sys.argv[2:]))))
