"""Small typed Win32 boundary. No foreground activation."""

import ctypes as C
import sys
from ctypes import wintypes as W
from functools import lru_cache

if sys.platform == "win32":
    user = C.WinDLL("user32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    user.GetForegroundWindow.restype = W.HWND
    user.GetAncestor.argtypes = [W.HWND, W.UINT]
    user.GetAncestor.restype = W.HWND
    user.GetWindowRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
    user.GetWindowThreadProcessId.argtypes = [W.HWND, C.POINTER(W.DWORD)]
    user.GetCursorPos.argtypes = [C.POINTER(W.POINT)]
    user.RegisterHotKey.argtypes = [W.HWND, C.c_int, W.UINT, W.UINT]
    user.UnregisterHotKey.argtypes = [W.HWND, C.c_int]
    user.GetAsyncKeyState.argtypes = [C.c_int]
    user.GetAsyncKeyState.restype = C.c_short
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    kernel.CloseHandle.argtypes = [W.HANDLE]


def dpi_awareness():
    # Must precede Qt and UIA. ERROR_ACCESS_DENIED means a manifest already set it.
    user.SetProcessDpiAwarenessContext.argtypes = [C.c_void_p]
    user.SetProcessDpiAwarenessContext(C.c_void_p(-4))


def cursor():
    point = W.POINT()
    if not user.GetCursorPos(C.byref(point)):
        raise C.WinError(C.get_last_error())
    return point.x, point.y


def foreground():
    return int(user.GetForegroundWindow() or 0)


def window_rect(hwnd):
    from .models import Rect

    rect = W.RECT()
    if not user.GetWindowRect(hwnd, C.byref(rect)):
        raise C.WinError(C.get_last_error())
    return Rect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)


def is_browser(hwnd):
    from pathlib import PureWindowsPath

    pid = W.DWORD()
    user.GetWindowThreadProcessId(hwnd, C.byref(pid))
    process = kernel.OpenProcess(0x1000, False, pid.value)
    if not process:
        return False
    try:
        buf, length = C.create_unicode_buffer(32768), W.DWORD(32768)
        if not kernel.QueryFullProcessImageNameW(process, 0, buf, C.byref(length)):
            return False
        return PureWindowsPath(buf.value).name.lower() in {"chrome.exe", "msedge.exe", "firefox.exe"}
    finally:
        kernel.CloseHandle(process)


def noactivate(hwnd):
    getter = user.GetWindowLongPtrW if C.sizeof(C.c_void_p) == 8 else user.GetWindowLongW
    setter = user.SetWindowLongPtrW if C.sizeof(C.c_void_p) == 8 else user.SetWindowLongW
    getter.argtypes, getter.restype = [W.HWND, C.c_int], C.c_ssize_t
    setter.argtypes, setter.restype = [W.HWND, C.c_int, C.c_ssize_t], C.c_ssize_t
    setter(hwnd, -20, getter(hwnd, -20) | 0x08000000 | 0x00000020 | 0x00080000 | 0x80)


def move_overlay(hwnd, x, y, size, height=None):
    user.SetWindowPos.argtypes = [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT]
    user.SetWindowPos(hwnd, W.HWND(-1), x, y, size, height or size, 0x10 | 0x40)


def cursor_clearance():
    """Physical footprint beyond the cursor hotspot, including enlarged hand cursors."""

    class CURSORINFO(C.Structure):
        _fields_ = [("cbSize", W.DWORD), ("flags", W.DWORD), ("hCursor", W.HANDLE), ("pt", W.POINT)]

    info = CURSORINFO(cbSize=C.sizeof(CURSORINFO))
    user.GetCursorInfo.argtypes = [C.POINTER(CURSORINFO)]
    if user.GetCursorInfo(C.byref(info)) and info.hCursor:
        return _cursor_clearance(int(info.hCursor))
    return max(32, user.GetSystemMetrics(13)), max(32, user.GetSystemMetrics(14))


@lru_cache(maxsize=64)
def _cursor_clearance(handle):
    class ICONINFO(C.Structure):
        _fields_ = [
            ("fIcon", W.BOOL),
            ("xHotspot", W.DWORD),
            ("yHotspot", W.DWORD),
            ("hbmMask", W.HANDLE),
            ("hbmColor", W.HANDLE),
        ]

    class BITMAP(C.Structure):
        _fields_ = [
            ("type", W.LONG),
            ("width", W.LONG),
            ("height", W.LONG),
            ("row", W.LONG),
            ("planes", W.WORD),
            ("bitsPixel", W.WORD),
            ("bits", C.c_void_p),
        ]

    gdi = C.WinDLL("gdi32", use_last_error=True)
    user.GetIconInfo.argtypes = [W.HANDLE, C.POINTER(ICONINFO)]
    gdi.GetObjectW.argtypes = [W.HANDLE, C.c_int, C.c_void_p]
    gdi.DeleteObject.argtypes = [W.HANDLE]
    info = ICONINFO()
    if not user.GetIconInfo(handle, C.byref(info)):
        return 32, 32
    try:
        bitmap = BITMAP()
        if not gdi.GetObjectW(info.hbmColor or info.hbmMask, C.sizeof(bitmap), C.byref(bitmap)):
            return 32, 32
        height = bitmap.height if info.hbmColor else bitmap.height // 2
        return max(16, bitmap.width - info.xHotspot), max(16, height - info.yHotspot)
    finally:
        for obj in (info.hbmMask, info.hbmColor):
            if obj:
                gdi.DeleteObject(obj)


def monitor_bounds(point):
    from .models import Rect

    class MONITORINFO(C.Structure):
        _fields_ = [("cbSize", W.DWORD), ("monitor", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]

    user.MonitorFromPoint.argtypes = [W.POINT, W.DWORD]
    user.MonitorFromPoint.restype = W.HANDLE
    user.GetMonitorInfoW.argtypes = [W.HANDLE, C.POINTER(MONITORINFO)]
    monitor = user.MonitorFromPoint(W.POINT(*point), 2)
    info = MONITORINFO(cbSize=C.sizeof(MONITORINFO))
    if not user.GetMonitorInfoW(monitor, C.byref(info)):
        raise C.WinError(C.get_last_error())
    r = info.monitor
    return Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def paste_keys(expected_hwnd):
    """A single SendInput batch; clipboard is prepared by the GUI controller."""
    _send(expected_hwnd, [(0x11, 0, 0), (0x56, 0, 0), (0x56, 0, 2), (0x11, 0, 2)])


def type_text(expected_hwnd, text):
    # Unicode packets bypass the keyboard layout. Never synthesize Enter or Tab.
    units = memoryview(text.encode("utf-16-le")).cast("H")
    _send(expected_hwnd, [(0, unit, flags) for unit in units for flags in (4, 6)])


def _send(expected_hwnd, keys):
    if foreground() != expected_hwnd:
        raise RuntimeError("Browser focus changed")

    class KEYBDINPUT(C.Structure):
        _fields_ = [
            ("wVk", W.WORD),
            ("wScan", W.WORD),
            ("dwFlags", W.DWORD),
            ("time", W.DWORD),
            ("dwExtraInfo", C.c_size_t),
        ]

    class MOUSEINPUT(C.Structure):
        _fields_ = [
            ("dx", W.LONG),
            ("dy", W.LONG),
            ("mouseData", W.DWORD),
            ("dwFlags", W.DWORD),
            ("time", W.DWORD),
            ("dwExtraInfo", C.c_size_t),
        ]

    class UNION(C.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(C.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", W.DWORD), ("u", UNION)]

    user.SendInput.argtypes = [W.UINT, C.POINTER(INPUT), C.c_int]
    events = (INPUT * len(keys))(
        *[INPUT(type=1, u=UNION(ki=KEYBDINPUT(key, scan, flags, 0, 0))) for key, scan, flags in keys]
    )
    sent = user.SendInput(len(keys), events, C.sizeof(INPUT))
    if sent != len(keys):
        if keys[0][0] == 0x11:
            releases = (INPUT * 2)(events[2], events[3])
            user.SendInput(2, releases, C.sizeof(INPUT))
        raise RuntimeError("SendInput rejected or partially sent; check field manually")


def set_autostart(enabled):
    import subprocess
    import winreg
    from pathlib import Path

    command = (
        [sys.executable]
        if getattr(sys, "frozen", False)
        else [str(Path(sys.executable).with_name("pythonw.exe")), "-m", "quiz_assistant"]
    )
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        if enabled:
            winreg.SetValueEx(key, "AIQuizAssistant", 0, winreg.REG_SZ, subprocess.list2cmdline(command))
        else:
            try:
                winreg.DeleteValue(key, "AIQuizAssistant")
            except FileNotFoundError:
                pass
