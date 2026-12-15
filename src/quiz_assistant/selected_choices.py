"""Build a choice question from a Windows text selection, without a screenshot."""

import hashlib
import json
from dataclasses import astuple

from .models import Rect


def _lines(text, boxes):
    """Plain notes must have one visible line per option, in reading order."""
    labels = [s.strip() for s in text.splitlines() if s.strip()]
    if len(labels) < 3 or len(labels) != len(boxes) or "\ufffc" in text:
        raise ValueError("Incomplete selection")
    if len(set(labels[1:])) != len(labels) - 1:
        raise ValueError("Ambiguous labels")
    return [
        {
            "name": name,
            "kind": "ListItemControl" if i else "TextControl",
            "id": str(i),
            "rect": list(astuple(box)),
        }
        for i, (name, box) in enumerate(zip(labels, boxes))
    ]


def _controls(nodes, text, boxes, crop):
    # Chrome may return an object replacement character for every radio/checkbox.
    # Restrict the lookup to controls touched by the actual selected text ranges.
    options = []
    for node in nodes:
        if node["kind"] not in {"RadioButtonControl", "CheckBoxControl", "ButtonControl", "ListItemControl"}:
            continue
        rect = Rect(*node["rect"])
        name = node["name"].strip()
        if not name or not any(rect.intersect(box) for box in boxes):
            continue
        if name not in text and "\ufffc" not in text:
            continue
        options.append(node)
    if text.count("\ufffc") > len(options):
        raise ValueError("Some selected controls are not visible")
    if len(options) < 2:
        return []
    options.sort(key=lambda n: (n["rect"][1], n["rect"][0]))
    first_y = options[0]["rect"][1]
    title = [
        n
        for n in nodes
        if n["kind"] == "TextControl"
        and n["rect"][1] < first_y
        and n["name"].strip() in text
        and any(Rect(*n["rect"]).intersect(box) for box in boxes)
    ]
    if not title:
        return []
    # Some browser providers expose just the small radio but no text label rectangle.
    # Only expand a vertical stack whose rows cannot overlap.
    if all(n["kind"] in {"RadioButtonControl", "CheckBoxControl"} for n in options):
        for node in options:
            x, y, width, height = node["rect"]
            pad = min(10, height // 2)
            row = Rect(x, y - pad, crop.x + crop.width - x, height + 2 * pad)
            if width < 48 and not any(
                abs(other["rect"][1] - y) < height + 2 * pad for other in options if other is not node
            ):
                node["ancestors"] = [*node.get("ancestors", []), {"rect": list(astuple(row))}]
    return title + options


def selected_snapshot(span, hwnd, point=None, manual=None, validate=False):
    from .automation import _snapshot
    from .win32 import foreground, is_browser, window_rect

    if not span or foreground() != hwnd:
        raise ValueError("No selection")
    text = span.GetText(8001).strip()
    boxes = [
        Rect(b.left, b.top, b.right - b.left, b.bottom - b.top)
        for b in span.GetBoundingRectangles()
        if b.right - b.left > 1 and b.bottom > b.top
    ]
    if not text or len(text) > 8000 or len(boxes) < 3 or len(boxes) > 150:
        raise ValueError("Select the question and options")
    window = window_rect(hwnd)
    left = min(b.x for b in boxes)
    right = max(b.x + b.width for b in boxes)
    top = min(b.y for b in boxes)
    bottom = max(b.y + b.height for b in boxes)
    crop = Rect(left - 32, top - 12, max(right - left, 400) + 64, bottom - top + 24).intersect(window)
    if not crop:
        raise ValueError("Selection outside window")
    previous_point = point
    point = (left, top)
    bounds = list(astuple(crop))
    nodes = []
    if is_browser(hwnd):
        try:
            tree = _snapshot(
                hwnd, point, bounds, validate=validate and bounds == manual and point == previous_point
            )
            nodes = _controls(tree["nodes"], text, boxes, crop)
        except (RuntimeError, OSError):
            if "\ufffc" in text:
                raise
    if not nodes:
        nodes = _lines(text, boxes)
    if foreground() != hwnd:
        raise ValueError("Window changed")
    signature = hashlib.sha256(json.dumps([text, bounds, nodes], sort_keys=True).encode()).hexdigest()
    return {
        "hwnd": hwnd,
        "point": point,
        "manual": bounds,
        "rect": bounds,
        "nodes": nodes,
        "signature": signature,
        "selected_choices": True,
    }
