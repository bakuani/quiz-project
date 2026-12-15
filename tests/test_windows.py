"""Native smoke tests; no typing, screenshots, browser activation or API calls."""

import ctypes
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows native API")


@pytest.fixture(scope="module")
def qt_app():
    from quiz_assistant.win32 import dpi_awareness

    dpi_awareness()
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_register_hotkey_and_parse(qt_app):
    from quiz_assistant.hotkeys import Hotkeys, parse_hotkey

    hotkeys = Hotkeys(lambda name: None)
    try:
        hotkeys.configure({"toggle": "CTRL+ALT+SHIFT+F23"})
        assert len(hotkeys.registered) == 1
        with pytest.raises(ValueError):
            hotkeys.configure({"toggle": "bad-key"})
        assert len(hotkeys.registered) == 1
        assert parse_hotkey("NUMPAD1") == (0x4000, 0x61)
    finally:
        hotkeys.close()
    assert not hotkeys.registered


def test_overlay_preserves_foreground(qt_app):
    from quiz_assistant.config import Settings
    from quiz_assistant.overlay import CursorOverlay
    from quiz_assistant.win32 import foreground, user

    before = foreground()
    overlay = CursorOverlay(Settings())
    try:
        overlay.flash("#7aaac4")
        overlay.tick()
        qt_app.processEvents()
        assert foreground() == before
        getter = user.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else user.GetWindowLongW
        style = getter(overlay.hwnd, -20)
        assert style & 0x08000000  # WS_EX_NOACTIVATE
        assert style & 0x20  # WS_EX_TRANSPARENT
        assert style & 0x80  # WS_EX_TOOLWINDOW
    finally:
        overlay.close()


def test_uia_api_available():
    import uiautomation as auto

    assert hasattr(auto.Control, "GetRuntimeId")
    assert hasattr(auto.Control, "GetTopLevelControl")
    assert hasattr(auto.Control, "HasKeyboardFocus")


def test_insertion_rejects_changed_foreground(monkeypatch):
    from quiz_assistant import win32

    monkeypatch.setattr(win32, "foreground", lambda: 123)
    with pytest.raises(RuntimeError, match="focus changed"):
        win32.paste_keys(456)


def test_missing_answer_does_not_insert():
    from types import SimpleNamespace

    from quiz_assistant.controller import Controller
    from quiz_assistant.models import Session

    notices = []
    owner = SimpleNamespace(session=Session(), ai_input=True, notify=notices.append)
    Controller.start_paste(owner)
    assert len(notices) == 1


def test_failed_focus_check_does_not_insert():
    from types import SimpleNamespace

    from quiz_assistant.controller import Controller

    notices = []
    owner = SimpleNamespace(paste_pending=True, notify=notices.append)
    Controller.finish_paste(owner, False)
    assert not owner.paste_pending
    assert len(notices) == 1


def test_cancelled_delayed_paste_does_not_resume():
    from types import SimpleNamespace

    from quiz_assistant.controller import Controller

    owner = SimpleNamespace(paste_pending=True, paste_token=2)
    Controller.wait_release(owner, 1)
    owner.paste_pending = False
    Controller.wait_release(owner, 2)


def test_broker_process_shutdown():
    from quiz_assistant.automation import AutomationBroker

    broker = AutomationBroker()
    try:
        assert broker.call("focused", hwnd=0) is False
        assert broker.process.is_alive()
    finally:
        broker.close()
    assert broker.process is None


def test_indicator_outside_enlarged_hand_cursor():
    from ctypes import wintypes

    from quiz_assistant.models import Rect
    from quiz_assistant.overlay import indicator_position
    from quiz_assistant.win32 import _cursor_clearance, user

    user.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user.LoadCursorW.restype = wintypes.HANDLE
    hand = user.LoadCursorW(None, ctypes.c_void_p(32649))  # IDC_HAND, without changing the user's cursor.
    clearance = _cursor_clearance(int(hand))
    assert clearance[0] > 0 and clearance[1] > 0
    bounds = Rect(-1920, 0, 1920, 1080)
    x, y = indicator_position((-1600, 100), (96, 96), (200, 36), bounds)
    assert x >= -1600 + 96 and y <= 100
    assert Rect(x, y, 200, 36).intersect(Rect(-1600, 100, 96, 96)) is None
    x, y = indicator_position((-2, 1078), (96, 96), (200, 36), bounds)
    assert bounds.contains(x, y) and bounds.contains(x + 199, y + 35)
    assert x + 200 < -2 and y + 36 < 1078


def test_mode_signal_is_distinct_and_does_not_analyze():
    from types import SimpleNamespace

    from quiz_assistant.controller import Controller
    from quiz_assistant.models import Session, State

    notices = []
    owner = SimpleNamespace(
        closing=False, enabled=True, ai_input=False, session=Session(), notify=notices.append
    )
    Controller.command(owner, "mode")
    assert not owner.ai_input and owner.session.state == State.IDLE
    assert notices and "NumPad 1" in notices[0]


def test_indicator_busy_and_flash_have_no_text(qt_app):
    from quiz_assistant.config import Settings
    from quiz_assistant.overlay import CursorOverlay

    overlay = CursorOverlay(Settings())
    try:
        overlay.tick(busy=True, demo=True)
        qt_app.processEvents()
        assert overlay.paint_text == ""
        overlay.flash("#c58a76", text="Ошибка: задайте область", symbol="!")
        overlay.tick()
        qt_app.processEvents()
        assert overlay.paint_text == ""
        assert overlay.paint_symbol == ""
    finally:
        overlay.close()


def test_error_cross_matches_ring_and_expires(qt_app):
    from quiz_assistant.config import Settings
    from quiz_assistant.overlay import CursorOverlay

    overlay = CursorOverlay(Settings())
    try:
        overlay.flash(overlay.settings.ready_color)
        overlay.tick()
        qt_app.processEvents()
        ring = overlay.grab().toImage()
        overlay.flash_error()
        overlay.tick(match=True)
        qt_app.processEvents()
        cross = overlay.grab().toImage()
        assert cross.size() == ring.size()
        assert overlay.paint_symbol == "×" and not overlay.paint_text
        assert overlay.paint_color == overlay.settings.ready_color
        x, y = cross.width() // 2, cross.height() // 2
        assert cross.pixelColor(x, y).alpha() > ring.pixelColor(x, y).alpha()
        assert cross.pixelColor(x, 0).alpha() == 0
        overlay.until = 0
        overlay.tick()
        assert not overlay.isVisible()
        overlay.tick(match=True)
        assert overlay.paint_color == overlay.settings.match_color and not overlay.paint_symbol
    finally:
        overlay.close()


def test_green_indicator_is_compact_and_outside_hand(qt_app, monkeypatch):
    from quiz_assistant import overlay as module
    from quiz_assistant.config import Settings
    from quiz_assistant.models import Rect
    from quiz_assistant.win32 import foreground, window_rect

    before = foreground()
    monkeypatch.setattr(module, "cursor", lambda: (400, 300))
    monkeypatch.setattr(module, "cursor_clearance", lambda: (96, 96))
    monkeypatch.setattr(module, "monitor_bounds", lambda point: Rect(0, 0, 1920, 1080))
    overlay = module.CursorOverlay(Settings())
    try:
        # Hover wins immediately over the readiness flash or the AI INPUT signal.
        overlay.flash("#b4a0da", text="AI INPUT включён", symbol="I")
        overlay.tick(match=True)
        qt_app.processEvents()
        rect = window_rect(overlay.hwnd)
        assert overlay.paint_color == overlay.settings.match_color
        assert overlay.paint_text == "" and overlay.paint_symbol == ""
        assert rect.width == rect.height
        assert not rect.intersect(Rect(400, 300, 96, 96))
        assert foreground() == before
        overlay.until = 0
        overlay.tick(match=False)
        assert not overlay.isVisible()
    finally:
        overlay.close()


async def test_real_codex_server_cancellation(tmp_path):
    import asyncio

    from quiz_assistant.codex_client import AppServer, CodexError, find_codex
    from quiz_assistant.config import Settings

    try:
        find_codex()
    except CodexError:
        pytest.skip("Codex CLI not installed")
    server = AppServer(Settings(), str(tmp_path))
    started = asyncio.Event()

    async def run():
        async with server:
            await server.request("initialize", {"clientInfo": {"name": "ai_quiz_test", "version": "0.1"}})
            started.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(run())
    try:
        await asyncio.wait_for(started.wait(), 10)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert server.process.returncode is not None


def test_last_answer_survives_stale_reset():
    from types import SimpleNamespace

    from quiz_assistant.controller import Controller
    from quiz_assistant.models import Session, State

    answer = object()
    owner = SimpleNamespace(
        future=None,
        session=Session(),
        paste_token=0,
        overlay=SimpleNamespace(until=0),
        update_status=lambda: None,
        last_answer=answer,
        last_review="Missing coordinates",
    )
    Controller.reset(owner, State.STALE)
    assert owner.last_answer is answer and owner.last_review == "Missing coordinates"


def test_geometry_validation_reuses_root_not_cursor_hit_test(monkeypatch):
    from types import SimpleNamespace

    import uiautomation as auto

    from quiz_assistant import automation, win32
    from quiz_assistant.models import Rect

    root = SimpleNamespace(
        Name="Question",
        ControlTypeName="GroupControl",
        IsOffscreen=False,
        BoundingRectangle=SimpleNamespace(left=0, top=0, right=500, bottom=300),
        GetRuntimeId=lambda: [1],
        GetChildren=lambda: [],
    )
    calls = []

    def hit_test(*args):
        calls.append(args)
        assert len(calls) == 1, "Validation must not hit-test the cursor or overlay again"
        return root

    monkeypatch.setattr(auto, "ControlFromPoint", hit_test)
    monkeypatch.setattr(automation, "_has_answer_controls", lambda root: True)
    root.GetParentControl = lambda: None
    monkeypatch.setattr(win32, "foreground", lambda: 999)
    monkeypatch.setattr(win32, "window_rect", lambda hwnd: Rect(0, 0, 1000, 800))
    try:
        first = automation._snapshot(999, (10, 10))
        repeated = automation._snapshot(999, (10, 10), validate=True)
        assert first["signature"] == repeated["signature"]
        assert len(calls) == 1
    finally:
        automation._ROOT_CACHE.clear()
