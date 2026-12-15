"""Temporary Windows keyboard hook. Keep only a press count, never the typed keys."""

import ctypes as C
import time
from ctypes import wintypes as W

from . import win32


def printable(key):
    return (
        key == 32
        or 48 <= key <= 57
        or 65 <= key <= 90
        or 0xBA <= key <= 0xC0
        or 0xDB <= key <= 0xDF
        or key == 0xE2
    )


def typing_text(text):
    return "".join(ch if ch.isprintable() else " " for ch in text.replace("\r\n", "\n"))


class TypingMode:
    def __init__(self):
        self.handle = None
        self.serial = 0
        self.position = 0
        self.target = None
        self.pending = 0
        self.checking = False
        self.cancelled = False
        self.text = ""

    def close(self):
        if self.handle:
            win32.user.UnhookWindowsHookEx(self.handle)
        self.handle = None
        self.serial += 1
        self.target = None
        self.pending = 0
        self.checking = self.cancelled = False
        self.position = 0
        self.text = ""

    def arm(self, hwnd, target, text):
        self.close()
        user = win32.user
        self.hwnd, self.target, self.text = hwnd, target, typing_text(text)
        self.checked = time.monotonic()
        callback = C.WINFUNCTYPE(C.c_ssize_t, C.c_int, W.WPARAM, W.LPARAM)
        user.SetWindowsHookExW.argtypes = [C.c_int, callback, W.HINSTANCE, W.DWORD]
        user.SetWindowsHookExW.restype = W.HANDLE
        user.UnhookWindowsHookEx.argtypes = [W.HANDLE]
        user.CallNextHookEx.argtypes = [W.HANDLE, C.c_int, W.WPARAM, W.LPARAM]
        user.CallNextHookEx.restype = C.c_ssize_t
        self.callback = callback(self._event)
        self.handle = user.SetWindowsHookExW(13, self.callback, None, 0)
        if not self.handle:
            self.close()
            raise C.WinError(C.get_last_error())

    def _event(self, code, message, address):
        if code == 0 and message in (0x100, 0x104) and self.handle and not self.cancelled:
            data = (W.DWORD * 3).from_address(address)
            if not data[2] & 0x10 and self.press(data[0]):
                return 1
        return win32.user.CallNextHookEx(None, code, message, address)

    def press(self, key):
        if key in (9, 13, 27) or win32.foreground() != self.hwnd or time.monotonic() - self.checked > 1:
            self.cancelled = True
            return False
        if not printable(key) or any(
            win32.user.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12, 0x5B, 0x5C)
        ):
            return False
        if self.position + self.pending < len(self.text):
            self.pending += 1
        return True

    def flush(self, identity):
        self.checking = False
        if self.cancelled or not identity or identity != self.target or win32.foreground() != self.hwnd:
            return False
        self.checked = time.monotonic()
        if self.pending:
            if any(win32.user.GetAsyncKeyState(k) & 0x8000 for k in (0x11, 0x12, 0x5B, 0x5C)):
                return True
            end = self.position + self.pending
            win32.type_text(self.hwnd, self.text[self.position : end])
            self.position, self.pending = end, 0
        return self.position < len(self.text)
