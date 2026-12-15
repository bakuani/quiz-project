import json

import httpx
import pytest

from quiz_assistant.config import Settings
from quiz_assistant.local_model import MODEL, LocalModel, decode, needs_image, request_body
from quiz_assistant.mapping import map_answers
from quiz_assistant.models import Rect

LOCAL = Settings(provider="local", demo=False)


def test_default_code_language_shared_by_providers():
    from quiz_assistant import codex_client, llm

    prompt = request_body(LOCAL, TEXT, None)["messages"][0]["content"]
    assert "use Java by default" in llm.CODE_LANGUAGE
    for system in (prompt, llm.SYSTEM, codex_client.SYSTEM):
        assert llm.CODE_LANGUAGE in system


CHOICE = {
    "nodes": [
        {"name": "Безопасные методы?", "kind": "TextControl"},
        *[
            {"kind": "CheckBoxControl", "name": name, "rect": [0, 30 + i * 50, 300, 45]}
            for i, name in enumerate(("HEAD", "GET", "PUT", "DELETE"))
        ],
    ]
}
TEXT = {
    "nodes": [
        {"name": "Опишите HTTP", "kind": "TextControl"},
        {"name": "Bold", "kind": "ButtonControl", "rect": [0, 0, 25, 25]},
        {"name": "", "editor": True, "kind": "GroupControl"},
    ]
}


def result(**values):
    return {"done": True, "message": {"content": json.dumps(values)}}


def test_local_select_and_hover():
    assert not needs_image(CHOICE)
    body = request_body(LOCAL, CHOICE, None)
    assert body["model"] == MODEL
    assert "images" not in body["messages"][1]
    assert body["format"]["properties"]["selected"]["items"]["enum"] == ["HEAD", "GET", "PUT", "DELETE"]
    answer = decode(CHOICE, result(selected=["HEAD", "GET"]))
    regions = map_answers(answer, CHOICE["nodes"], Rect(0, 0, 500, 500))
    assert [r.text for r in regions if r.selected_by_model] == ["HEAD", "GET"]


def test_local_editor():
    assert not needs_image(TEXT)
    assert request_body(LOCAL, TEXT, None)["format"]["required"] == ["text"]
    assert decode(TEXT, result(text="Ответ")).text_answer == "Ответ"


def test_local_image():
    assert needs_image({"nodes": []})
    assert not needs_image(dict(CHOICE, manual=[0, 0, 320, 200]))
    assert needs_image({"nodes": [*CHOICE["nodes"], {"kind": "ImageControl", "name": ""}]})
    body = request_body(LOCAL, {"nodes": []}, "png")
    assert body["messages"][1]["images"] == ["png"]
    assert decode({"nodes": []}, result(selected=[], text="42")).text_answer == "42"


def test_manual_radio_uses_compact_choice_and_ignores_navigation():
    snapshot = {
        "manual": [0, 0, 500, 250],
        "nodes": [
            {"kind": "TextControl", "name": "Столица Франции?", "rect": [10, 10, 200, 25]},
            {"kind": "RadioButtonControl", "name": "Рим", "rect": [10, 50, 15, 15]},
            {"kind": "RadioButtonControl", "name": "", "rect": [10, 95, 15, 15]},
            {"kind": "TextControl", "name": "Париж", "rect": [36, 92, 120, 22]},
            {"kind": "ButtonControl", "name": "Далее", "rect": [10, 140, 200, 50]},
            {"kind": "ImageControl", "name": "", "rect": [10, 200, 16, 16]},
        ],
    }
    assert not needs_image(snapshot)
    body = request_body(LOCAL, snapshot, None)
    assert body["format"]["properties"]["choice"]["enum"] == ["1", "2"]
    assert body["options"]["num_predict"] <= 24
    assert "images" not in body["messages"][1]
    answer = decode(snapshot, result(choice="2"))
    assert answer.options[1].text == "Париж" and answer.selected_option_ids == ["1"]
    snapshot["nodes"].append({"kind": "RadioButtonControl", "name": "", "rect": [10, 180, 15, 15]})
    assert needs_image(snapshot)


async def test_timeout_stops_local_worker(monkeypatch):
    model = LocalModel()
    stopped = []

    async def start(client):
        raise TimeoutError

    monkeypatch.setattr(model, "start", start)
    monkeypatch.setattr(model, "close", lambda: stopped.append(True))
    with pytest.raises(RuntimeError, match="40"):
        await model.analyze(LOCAL, CHOICE)
    assert stopped


@pytest.mark.parametrize(
    "invalid",
    [
        result(selected=[]),
        result(selected=["missing"]),
        result(text="bad"),
        result(selected=["HEAD"]) | {"done_reason": "length"},
        result(selected="GET"),
    ],
)
def test_local_reject_incomplete(invalid):
    with pytest.raises(ValueError):
        decode(CHOICE, invalid)


async def test_local_never_uses_external_url_or_redirect(monkeypatch):
    model = LocalModel()
    calls = []

    async def start(client):
        assert not client.trust_env and not client.follow_redirects
        model.url = "http://127.0.0.1:12345"

    async def post(client, url, json):
        calls.append(url)
        return httpx.Response(
            307, headers={"Location": "https://example.org"}, request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(model, "start", start)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with pytest.raises(RuntimeError, match="LOCAL"):
        await model.analyze(LOCAL, CHOICE)
    assert calls == ["http://127.0.0.1:12345/api/chat"]


def test_free_response_needs_no_source_editor():
    text = {"free_response": True, "nodes": [{"kind": "TextControl", "name": "Опишите HTTP"}]}
    assert not needs_image(text)
    assert request_body(LOCAL, text, None)["format"]["required"] == ["text"]
    assert decode(text, result(text="Пример")).text_answer == "Пример"
    crop = {"free_response": True, "nodes": []}
    assert needs_image(crop)
    assert request_body(LOCAL, crop, "png")["format"]["required"] == ["text"]
