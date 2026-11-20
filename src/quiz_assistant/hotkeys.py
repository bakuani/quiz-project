from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter

from .win32 import user


def parse_hotkey(value):
    parts = value.upper().replace(" ", "").split("+")
    modifiers = 0x4000  # MOD_NOREPEAT
    modifier_keys = {"CTRL": 2, "SHIFT": 4, "ALT": 1, "WIN": 8}
    for part in parts[:-1]:
        if part not in modifier_keys:
            raise ValueError("Unknown modifier: " + part)
        modifiers |= modifier_keys[part]
    key = parts[-1]
    keys = {**{f"NUMPAD{i}": 0x60 + i for i in range(10)}, **{f"F{i}": 0x6F + i for i in range(1, 25)}}
    if key in keys:
        vk = keys[key]
    elif len(key) == 1 and key.isascii() and key.isalnum():
        vk = ord(key)
    else:
        raise ValueError("Use NUMPAD0..9, F1..F24, A..Z or 0..9")
    return modifiers, vk


class Hotkeys(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.registered = {}

    def configure(self, bindings, enabled=True):
        parsed = [
            (name, *parse_hotkey(value)) for name, value in bindings.items() if enabled or name == "toggle"
        ]
        if len({(m, k) for _, m, k in parsed}) != len(parsed):
            raise ValueError("Hotkey combinations must be unique")
        old = self.registered.copy()
        self.close()
        try:
            for index, (name, modifiers, vk) in enumerate(parsed, 0x5100):
                if not user.RegisterHotKey(None, index, modifiers, vk):
                    raise RuntimeError(f"Cannot register hotkey: {bindings[name]}")
                self.registered[index] = (name, modifiers, vk)
        except Exception:
            self.close()
            for index, (name, modifiers, vk) in old.items():
                if user.RegisterHotKey(None, index, modifiers, vk):
                    self.registered[index] = (name, modifiers, vk)
            raise

    def nativeEventFilter(self, event_type, message):
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x0312 and msg.wParam in self.registered:
            self.callback(self.registered[msg.wParam][0])
            return True, 0
        return False, 0

    def close(self):
        for index in self.registered:
            user.UnregisterHotKey(None, index)
        self.registered.clear()
