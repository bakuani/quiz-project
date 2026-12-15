import time

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .win32 import cursor, cursor_clearance, monitor_bounds, move_overlay, noactivate


def indicator_position(point, clearance, size, bounds):
    """Keep the badge outside the cursor bitmap and inside its physical monitor."""
    x, y = point
    width, height = size
    left = x + clearance[0] + 10
    # Beside the hotspot, not below the hand where it could overlap the next answer row.
    top = y - height // 2
    if left + width > bounds.x + bounds.width:
        left = x - width - 10
    if top + height > bounds.y + bounds.height:
        top = y - height - 10
    return (
        max(bounds.x, min(left, bounds.x + bounds.width - width)),
        max(bounds.y, min(top, bounds.y + bounds.height - height)),
    )


class CursorOverlay(QWidget):
    def __init__(self, settings):
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.settings = settings
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.color, self.until = None, 0
        self.text, self.symbol = "", ""
        self.resize(settings.indicator_size, settings.indicator_size)
        self.hwnd = int(self.winId())
        noactivate(self.hwnd)

    def flash(self, color, duration=1.5, text="Готово", symbol="✓"):
        self.color, self.until = color, time.monotonic() + duration
        self.text, self.symbol = "", ""

    def flash_error(self):
        self.flash(self.settings.ready_color, 3)
        self.symbol = "×"

    def tick(self, match=False, busy=False, demo=False, provider="api"):
        self.busy = busy
        if busy:
            color = self.settings.ready_color
            self.paint_text = ""
            self.paint_symbol = ""
        elif self.symbol == "×" and time.monotonic() < self.until:
            color, self.paint_text, self.paint_symbol = self.color, "", self.symbol
        elif match:
            color, self.paint_text, self.paint_symbol = self.settings.match_color, "", ""
        elif time.monotonic() < self.until:
            color, self.paint_text, self.paint_symbol = self.color, self.text, self.symbol
        else:
            self.hide()
            return
        self.paint_color = color
        height = max(6, self.settings.indicator_size)
        width = height
        point = cursor()
        ratio = self.devicePixelRatioF()
        physical_size = (round(width * ratio), round(height * ratio))
        x, y = indicator_position(point, cursor_clearance(), physical_size, monitor_bounds(point))
        if not self.isVisible():
            self.show()
        move_overlay(self.hwnd, x, y, *physical_size)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(getattr(self, "paint_color", self.settings.ready_color))
        color.setAlphaF(self.settings.opacity)
        height = self.height()
        circle = QRectF(1, 1, height - 2, height - 2)
        painter.setPen(QPen(color, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if getattr(self, "busy", False):
            painter.drawArc(circle, int(time.monotonic() * -240) % 360 * 16, 260 * 16)
        elif getattr(self, "paint_symbol", "") == "×":
            painter.drawLine(circle.topLeft(), circle.bottomRight())
            painter.drawLine(circle.topRight(), circle.bottomLeft())
        else:
            painter.drawEllipse(circle)

    def nativeEvent(self, event_type, message):
        from ctypes import wintypes

        msg = wintypes.MSG.from_address(int(message))
        if msg.message == 0x0084:
            return True, -1  # HTTRANSPARENT
        if msg.message == 0x0021:
            return True, 3  # MA_NOACTIVATE
        return super().nativeEvent(event_type, message)
