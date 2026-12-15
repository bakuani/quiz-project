import time
from types import SimpleNamespace

import pytest

from quiz_assistant import win32
from quiz_assistant.automation import _editable
from quiz_assistant.typing_mode import TypingMode, typing_text


@pytest.fixture
def mode(monkeypatch):
    monkeypatch.setattr(win32, "foreground", lambda: 22)
    monkeypatch.setattr(win32, "user", SimpleNamespace(GetAsyncKeyState=lambda k: 0), raising=False)
    mode = TypingMode()
    mode.hwnd, mode.target, mode.text, mode.checked = 22, "field", "Я🙂", time.monotonic()
    return mode


def test_typing_count_and_completion(mode, monkeypatch):
    calls = []
    monkeypatch.setattr(win32, "type_text", lambda h, s: calls.append((h, s)))
    assert mode.press(65) and mode.press(80)
    assert not mode.flush("field")
    assert calls == [(22, "Я🙂")]
    assert typing_text("a\r\nb\tc") == "a b c"


@pytest.mark.parametrize("key", [9, 13, 27])
def test_navigation_cancels(mode, key):
    assert not mode.press(key)
    assert mode.cancelled


def test_recheck_before_output(mode, monkeypatch):
    monkeypatch.setattr(win32, "type_text", lambda *args: pytest.fail("wrong target"))
    assert mode.press(65)
    assert not mode.flush("other")
    monkeypatch.setattr(win32, "foreground", lambda: 23)
    assert not mode.flush("field")
    assert not mode.press(66)


def test_shortcuts_untouched(mode, monkeypatch):
    monkeypatch.setattr(win32.user, "GetAsyncKeyState", lambda k: 0x8000 if k == 17 else 0)
    assert not mode.press(86)
    assert not mode.press(0x61)
    assert not mode.pending


def test_rich_editor_and_readonly():
    pytest.importorskip("uiautomation")
    field = SimpleNamespace(
        ControlTypeName="GroupControl",
        IsKeyboardFocusable=True,
        IsEnabled=True,
        IsPassword=False,
        AriaRole="group",
        AriaProperties="multiline=true",
        GetPattern=lambda _: object(),
        GetLegacyIAccessiblePattern=lambda: None,
    )
    assert _editable(field)
    field.IsPassword = True
    assert not _editable(field)
    field.IsPassword = False
    field.AriaProperties = "readonly=true;multiline=true"
    assert not _editable(field)
    field.AriaProperties = ""
    field.ControlTypeName = "DocumentControl"
    assert not _editable(field)
