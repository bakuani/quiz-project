import json

import httpx
import pytest

from quiz_assistant.config import Settings
from quiz_assistant.local_model import MODEL, LocalModel, decode, needs_image, request_body
from quiz_assistant.mapping import map_answers
from quiz_assistant.models import Rect

LOCAL = Settings(provider="local", demo=False)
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
    assert needs_image(dict(CHOICE, manual=[0, 0, 320, 200]))
    assert needs_image({"nodes": [*CHOICE["nodes"], {"kind": "ImageControl", "name": ""}]})
    body = request_body(LOCAL, {"nodes": []}, "png")
    assert body["messages"][1]["images"] == ["png"]
    assert decode({"nodes": []}, result(selected=[], text="42")).text_answer == "42"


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
