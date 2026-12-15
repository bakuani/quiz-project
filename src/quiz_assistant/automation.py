"""UIA runs in a disposable process: an unresponsive provider cannot hang Qt."""

import base64
import hashlib
import json
import multiprocessing as mp
import threading
import time
from dataclasses import asdict
from io import BytesIO

from .models import Rect


def _rect(control):
    r = control.BoundingRectangle
    return Rect(int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))


_ROOT_CACHE = {}


def _editable(control, *, focused=False):
    kind = control.ControlTypeName
    if not focused and kind not in {
        "EditControl",
        "DocumentControl",
        "GroupControl",
        "PaneControl",
        "CustomControl",
    }:
        return False
    if not getattr(control, "IsKeyboardFocusable", False) or control.IsPassword or not control.IsEnabled:
        return False
    role = (control.AriaRole or "").lower()
    attrs = (control.AriaProperties or "").lower()
    if "readonly=true" in attrs or "disabled=true" in attrs:
        return False
    value = getattr(control, "GetValuePattern", lambda: None)()
    if value and value.IsReadOnly:
        return False
    import uiautomation as auto

    if focused:
        text = control.GetPattern(auto.PatternId.TextPattern)
        if text:
            ranges = text.GetSelection()
            # UIA_IsReadOnlyAttributeId. Missing or mixed values are not proof of writability.
            if len(ranges) == 1:
                readonly = ranges[0].GetAttributeValue(40015)
                if isinstance(readonly, bool):
                    return not readonly
    if kind == "EditControl" or role in {"textbox", "searchbox"}:
        return True
    if (focused or "multiline=true" in attrs) and control.GetPattern(auto.PatternId.TextEditPattern):
        return True
    legacy = control.GetLegacyIAccessiblePattern()
    if legacy and legacy.Role == 42 and not legacy.State & 0x40:  # ROLE_SYSTEM_TEXT, not read-only
        return True
    # A normal document also exposes TextPattern. Require evidence of editability.
    return bool(value and kind == "DocumentControl" and "multiline=true" in attrs)


def _selection(auto, hwnd, *, with_range=False):
    """Read only the explicit selection. Never fetch the entire note or clipboard."""
    from .win32 import foreground

    if not hwnd or foreground() != hwnd:
        return ""
    field = auto.GetFocusedControl()
    if not field or not field.HasKeyboardFocus or int(field.GetTopLevelControl().NativeWindowHandle) != hwnd:
        return ""
    for _ in range(10):
        if not field or field.IsPassword or field.ControlTypeName == "WindowControl":
            break
        pattern = field.GetPattern(auto.PatternId.TextPattern)
        if pattern:
            ranges = pattern.GetSelection()
            if len(ranges) == 1:
                text = ranges[0].GetText(8001)
                if text.strip() and len(text) <= 8000 and foreground() == hwnd:
                    return ranges[0].Clone() if with_range else text.strip()
        field = field.GetParentControl()
    return ""


def _focused(auto, hwnd):
    from .win32 import foreground

    if not hwnd or foreground() != hwnd:
        return False
    field = auto.GetFocusedControl()
    if not field or not field.HasKeyboardFocus or field.IsOffscreen or not _editable(field, focused=True):
        return False
    if int(field.GetTopLevelControl().NativeWindowHandle) != hwnd:
        return False
    identity = str(field.GetRuntimeId())
    if not identity or identity in {"None", "[]"}:
        return False
    return identity if foreground() == hwnd else False


def _has_answer_controls(root):
    pending = [(root, 0)]
    visited = 0
    while pending and visited < 100:
        node, depth = pending.pop()
        visited += 1
        if node.IsOffscreen:
            continue
        kind = node.ControlTypeName
        r = _rect(node)
        if kind in {
            "RadioButtonControl",
            "CheckBoxControl",
            "EditControl",
            "ComboBoxControl",
            "ListItemControl",
        }:
            return True
        if r.height >= 24 and _editable(node):
            return True
        if kind == "ButtonControl" and r.width >= 150 and 18 <= r.height <= 160:
            return True
        if depth < 6:
            pending.extend((child, depth + 1) for child in node.GetChildren())
    return False


def _snapshot(hwnd, point, manual=None, validate=False):
    import uiautomation as auto

    from .win32 import foreground, window_rect

    if foreground() != hwnd:
        raise RuntimeError("Browser is no longer foreground")
    window = window_rect(hwnd)
    if not window.contains(*point):
        raise RuntimeError("Cursor must be inside the active browser")
    key = (hwnd, tuple(point), tuple(manual) if manual else None)
    root = _ROOT_CACHE.get(key) if validate else None
    # Prefer the nearest semantic group with enough room for one question.
    # Never silently promote to the whole browser/document.
    semantic = root is not None
    if not validate and not manual:
        root = auto.ControlFromPoint(*point)
        for _ in range(9):
            if not root:
                break
            r = _rect(root)
            if (
                root.ControlTypeName in {"GroupControl", "PaneControl"}
                and 200 <= r.width <= 1500
                and 90 <= r.height <= 4000
                and _has_answer_controls(root)
            ):
                semantic = True
                break
            if root.ControlTypeName in {"DocumentControl", "WindowControl"}:
                break
            root = root.GetParentControl()
    if manual:
        crop = Rect(*manual).intersect(window)
        if not crop or crop.width < 20 or crop.height < 20:
            raise RuntimeError("Invalid manual region")
        if not validate:
            # The pointer may be outside the marked region after setting the corners.
            # Start inside it and stop at the first ancestor covering the whole crop.
            root = auto.ControlFromPoint(crop.x + crop.width // 2, crop.y + crop.height // 2)
            while root and _rect(root).intersect(crop) != crop:
                root = root.GetParentControl()
            root = root or auto.ControlFromHandle(hwnd)
    elif semantic:
        crop = _rect(root).intersect(window)
    else:
        raise RuntimeError("Question boundary is ambiguous. Mark corners with Ctrl+Shift+F8/F9")
    if root is None:
        raise RuntimeError("Question accessibility root is no longer available")
    # A long chat message can extend above the viewport; don't capture browser chrome.
    parent = root
    for _ in range(24):
        if not parent:
            break
        if parent.ControlTypeName == "DocumentControl":
            crop = crop.intersect(_rect(parent))
            break
        parent = parent.GetParentControl()
    if not crop:
        raise RuntimeError("Question is outside the visible document")
    if not validate:
        _ROOT_CACHE.clear()
        _ROOT_CACHE[key] = root
    nodes = []
    count = 0
    started = time.monotonic()

    def walk(control, depth, ancestors=()):
        nonlocal count
        count += 1
        if count > 1600 or depth > 22 or time.monotonic() - started > 2:
            raise RuntimeError("UIA tree too large; use a smaller semantic question group")
        r = _rect(control)
        if r.width > 0 and r.height > 0 and not r.intersect(crop):
            return
        if r.intersect(crop) and not control.IsOffscreen:
            name = control.Name[:4000]
            kind = control.ControlTypeName
            editor = _editable(control)
            if (
                editor
                or name
                or kind
                in {
                    "ImageControl",
                    "EditControl",
                    "ComboBoxControl",
                    "RadioButtonControl",
                    "CheckBoxControl",
                    "ButtonControl",
                    "ListItemControl",
                }
            ):
                node = {
                    "name": name,
                    "kind": kind,
                    "rect": list(asdict(r).values()),
                    "id": str(control.GetRuntimeId()),
                    "ancestors": list(ancestors[-4:]),
                }
                if editor:
                    node["editor"] = True
                if kind in {"RadioButtonControl", "CheckBoxControl", "ListItemControl"}:
                    try:
                        element = control.Element.CurrentLabeledBy
                        if element:
                            label = auto.Control(element=element)
                            node["label"] = {
                                "name": label.Name[:4000],
                                "rect": list(asdict(_rect(label)).values()),
                            }
                    except Exception:
                        # Some browser providers omit the optional UIA label relationship.
                        pass
                nodes.append(node)
                if editor:
                    return  # Typed text and formatting spans are not question content.
        parent = {
            "id": str(control.GetRuntimeId()),
            "kind": control.ControlTypeName,
            "rect": list(asdict(r).values()),
        }
        for child in control.GetChildren():
            walk(child, depth + 1, (*ancestors, parent))

    walk(root, 0)
    if foreground() != hwnd:
        raise RuntimeError("Foreground changed during capture")
    signature = hashlib.sha256(
        json.dumps([asdict(window), nodes], ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return {
        "hwnd": hwnd,
        "point": point,
        "manual": manual,
        "rect": list(asdict(crop).values()),
        "nodes": nodes,
        "signature": signature,
    }


def _serve(connection):
    from .win32 import dpi_awareness

    dpi_awareness()
    import uiautomation as auto

    selected_range = None
    with auto.UIAutomationInitializerInThread():
        while True:
            try:
                operation, data = connection.recv()
            except EOFError:
                return
            try:
                if operation == "choices":
                    from .selected_choices import selected_snapshot

                    if not data.get("validate"):
                        selected_range = _selection(auto, data["hwnd"], with_range=True)
                    result = selected_snapshot(selected_range, **data)
                elif operation == "snapshot":
                    if not data.get("validate"):
                        selected_range = None
                    result = _snapshot(**data)
                elif operation == "focused":
                    result = _focused(auto, **data)
                elif operation == "selection":
                    result = _selection(auto, **data)
                else:
                    raise RuntimeError("Unknown UIA operation")
                connection.send((True, result))
            except Exception:
                if operation == "choices":
                    connection.send((False, "Выделите вопрос со всеми вариантами и нажмите NumPad 6"))
                    continue
                if operation == "snapshot" and data.get("manual"):
                    # Vision-only fallback: no UIA geometry is claimed as verified.
                    try:
                        from .win32 import foreground, window_rect

                        if foreground() != data["hwnd"]:
                            raise RuntimeError("Foreground changed")
                        crop = Rect(*data["manual"]).intersect(window_rect(data["hwnd"]))
                        if not crop or crop.width < 20 or crop.height < 20:
                            raise RuntimeError("Invalid crop")
                        connection.send(
                            (
                                True,
                                {
                                    "hwnd": data["hwnd"],
                                    "point": data["point"],
                                    "manual": data["manual"],
                                    "rect": list(asdict(crop).values()),
                                    "nodes": [],
                                    "signature": "vision-only:" + str(crop),
                                },
                            )
                        )
                        continue
                    except Exception:
                        pass
                # Provider errors may contain page text. Never propagate raw error payloads.
                connection.send((False, "Не определена область вопроса. Задайте углы Ctrl+Shift+F8/F9"))


class AutomationBroker:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.connection = None

    def call(self, operation, **data):
        with self.lock:
            if not self.process or not self.process.is_alive():
                self._stop()
                parent, child = mp.get_context("spawn").Pipe()
                self.connection = parent
                self.process = mp.get_context("spawn").Process(target=_serve, args=(child,), daemon=True)
                self.process.start()
                child.close()
            try:
                self.connection.send((operation, data))
                if not self.connection.poll(4):
                    raise TimeoutError("UI Automation timed out")
                success, result = self.connection.recv()
                if not success:
                    raise RuntimeError(result)
                return result
            except (EOFError, BrokenPipeError, TimeoutError):
                self._stop()
                raise RuntimeError("UI Automation timed out or stopped") from None

    def _stop(self):
        if self.connection:
            self.connection.close()
            self.connection = None
        if self.process:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(timeout=1)
            self.process = None

    def close(self):
        with self.lock:
            self._stop()


def capture_image(rect: Rect, max_edge: int) -> str:
    import mss
    from PIL import Image, ImageStat

    with mss.mss() as screen:
        shot = screen.grab({"left": rect.x, "top": rect.y, "width": rect.width, "height": rect.height})
        image = Image.frombytes("RGB", shot.size, shot.rgb)
    if max(ImageStat.Stat(image).stddev) < 1:
        raise RuntimeError("Capture is blank or protected")
    image.thumbnail((max_edge, max_edge))
    output = BytesIO()
    image.save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode("ascii")
