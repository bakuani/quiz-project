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


def test_focus_accepts_writable_text_without_known_control_type(monkeypatch):
    from quiz_assistant.automation import _focused

    auto = pytest.importorskip("uiautomation")
    monkeypatch.setattr(win32, "foreground", lambda: 42)
    span = SimpleNamespace(GetAttributeValue=lambda attr: False)
    pattern = SimpleNamespace(GetSelection=lambda: [span])
    field = SimpleNamespace(
        ControlTypeName="OtherControl",
        IsKeyboardFocusable=True,
        IsEnabled=True,
        IsPassword=False,
        AriaRole="",
        AriaProperties="",
        HasKeyboardFocus=True,
        IsOffscreen=False,
        GetPattern=lambda pid: pattern,
        GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=42),
        GetRuntimeId=lambda: [12, 13],
    )
    api = SimpleNamespace(GetFocusedControl=lambda: field, PatternId=auto.PatternId)
    assert _focused(api, 42) == "[12, 13]"
    assert not _focused(api, 43)
    span.GetAttributeValue = lambda attr: True
    assert not _focused(api, 42)
    span.GetAttributeValue = lambda attr: False
    field.IsPassword = True
    assert not _focused(api, 42)


def test_selection_reads_only_highlighted_text(monkeypatch):
    from quiz_assistant.automation import _selection

    monkeypatch.setattr(win32, "foreground", lambda: 15)
    span = SimpleNamespace(GetText=lambda limit: " Вопрос ")
    field = SimpleNamespace(
        HasKeyboardFocus=True,
        IsPassword=False,
        ControlTypeName="DocumentControl",
        GetTopLevelControl=lambda: SimpleNamespace(NativeWindowHandle=15),
        GetParentControl=lambda: None,
        GetPattern=lambda pid: SimpleNamespace(GetSelection=lambda: [span]),
    )
    api = SimpleNamespace(GetFocusedControl=lambda: field, PatternId=SimpleNamespace(TextPattern=1))
    assert _selection(api, 15) == "Вопрос"
    assert not _selection(api, 16)
    field.IsPassword = True
    assert not _selection(api, 15)
    field.IsPassword = False
    span.GetText = lambda limit: "a" * limit
    assert not _selection(api, 15)


def test_old_hotkeys_get_new_commands():
    from quiz_assistant.config import Settings

    old = Settings().hotkeys
    del old["copy"], old["selection"]
    migrated = Settings(hotkeys=old).hotkeys
    assert migrated["selection"] == "NUMPAD4" and migrated["copy"] == "NUMPAD5"
