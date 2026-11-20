import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, AuthenticationError

from quiz_assistant.config import Settings
from quiz_assistant.llm import analyze


class FakeClient:
    def __init__(self, response=None, error=None, block=False):
        self.chat = SimpleNamespace(completions=self)
        self.response, self.error, self.block = response, error, block
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def create(self, **kwargs):
        self.request = kwargs
        if self.block:
            await asyncio.Event().wait()
        if self.error:
            raise self.error
        return self.response


def response(data, reason="stop"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=reason, message=SimpleNamespace(refusal=None, content=json.dumps(data))
            )
        ]
    )


SNAPSHOT = {"point": [1, 1], "rect": [0, 0, 200, 200], "nodes": []}
DATA = dict(
    question_type="text",
    question="HTTP?",
    options=[],
    selected_option_ids=[],
    text_answer="Протокол\n😊",
    confidence=0.9,
    explanation="OK",
    requires_review=False,
)


async def test_request_and_schema():
    client = FakeClient(response(DATA))
    answer = await analyze(Settings(), "secret", SNAPSHOT, "base64", client_factory=lambda **kw: client)
    assert answer.text_answer == DATA["text_answer"]
    assert client.request["response_format"]["json_schema"]["strict"]
    assert len(client.request["messages"][1]["content"]) == 2
    assert client.closed


@pytest.mark.parametrize(
    "error",
    [
        APIConnectionError(request=httpx.Request("POST", "https://example.com")),
        AuthenticationError(
            "bad key",
            response=httpx.Response(401, request=httpx.Request("POST", "https://example.com")),
            body=None,
        ),
    ],
)
async def test_network_errors_close_client(error):
    client = FakeClient(error=error)
    with pytest.raises(type(error)):
        await analyze(Settings(), "secret", SNAPSHOT, client_factory=lambda **kw: client)
    assert client.closed


async def test_cancel_closes_client():
    client = FakeClient(block=True)
    task = asyncio.create_task(analyze(Settings(), "secret", SNAPSHOT, client_factory=lambda **kw: client))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.closed


async def test_truncated_response():
    client = FakeClient(response(DATA, "length"))
    with pytest.raises(ValueError):
        await analyze(Settings(), "secret", SNAPSHOT, client_factory=lambda **kw: client)
