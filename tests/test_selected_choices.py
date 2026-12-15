import pytest

from quiz_assistant.config import Settings
from quiz_assistant.local_model import decode, request_body
from quiz_assistant.mapping import map_answers
from quiz_assistant.models import Rect
from quiz_assistant.selected_choices import _controls, _lines


def test_legacy_bindings_keep_text_command():
    old = Settings().hotkeys
    del old["choices"]
    migrated = Settings(hotkeys=old).hotkeys
    assert migrated["choices"] == "NUMPAD6"
    assert migrated["selection"] == "NUMPAD4"
    assert migrated["analyze"] == "NUMPAD1"


def test_selected_plain_multiple():
    boxes = [Rect(10, i * 30, 90, 20) for i in range(4)]
    snapshot = {"nodes": _lines("Простые числа?\r2\r3\r4", boxes)}
    body = request_body(Settings(), snapshot, None)
    assert body["format"]["properties"]["selected"]["items"]["enum"] == ["2", "3", "4"]
    answer = decode(snapshot, {"done": True, "message": {"content": '{"selected":["2","3"]}'}})
    regions = map_answers(answer, snapshot["nodes"], Rect(0, 0, 300, 300))
    assert [r.selected_by_model for r in regions] == [True, True, False]


@pytest.mark.parametrize("text", ["Вопрос?", "Вопрос?\nA\nA", "Вопрос?\nA\nB\nC"])
def test_incomplete_or_ambiguous(text):
    with pytest.raises(ValueError):
        _lines(text, [Rect(0, i * 30, 100, 20) for i in range(3)])


def test_chrome_embedded_radios_ignore_neighbours():
    boxes = [Rect(20, 10, 200, 24), Rect(20, 60, 16, 16), Rect(20, 110, 16, 16)]
    nodes = [
        {"name": "Столица?", "kind": "TextControl", "rect": [20, 10, 200, 24]},
        *[
            {"name": name, "kind": "RadioButtonControl", "rect": [20, 60 + i * 50, 16, 16]}
            for i, name in enumerate(["Рим", "Париж", "Вена"])
        ],
    ]
    crop = Rect(0, 0, 500, 180)
    selected = _controls(nodes, "Столица?\n\ufffc\n\ufffc", boxes, crop)
    assert [n["name"] for n in selected] == ["Столица?", "Рим", "Париж"]
    answer = decode({"nodes": selected}, {"done": True, "message": {"content": '{"choice":"2"}'}})
    assert map_answers(answer, selected, crop)[1].rect.contains(230, 120)
    with pytest.raises(ValueError):
        _controls(nodes, "Столица?\n\ufffc\n\ufffc\n\ufffc", boxes, crop)
