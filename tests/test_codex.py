import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from quiz_assistant.codex_client import AppServer, CodexError, analyze_codex, find_codex, server_command
from quiz_assistant.config import Settings

SNAPSHOT = {"point": [10, 10], "rect": [0, 0, 300, 100], "nodes": []}
ANSWER = (
    '{"question_type":"numeric","question":"6 x 7?","options":[],"selected_option_ids":[],'
    '"text_answer":"42","confidence":0.9,"explanation":"Multiplication","requires_review":false}'
)


class FakeServer:
    def __init__(self, account="chatgpt", answer=ANSWER, status="completed", block=False):
        self.account, self.answer, self.status, self.block = account, answer, status, block
        self.requests, self.sent, self.closed = [], [], False
        self.started = asyncio.Event()
        self.events = [
            {
                "method": "item/completed",
                "params": {
                    "threadId": "t",
                    "turnId": "u",
                    "item": {"type": "agentMessage", "id": "msg", "text": answer},
                },
            },
            {
                "method": "turn/completed",
                "params": {
                    "threadId": "t",
                    "turn": {"id": "u", "status": status, "error": {"codexErrorInfo": "usageLimitExceeded"}},
                },
            },
        ]

    def factory(self, settings, cwd):
        self.cwd = cwd
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def request(self, method, params):
        self.requests.append((method, params))
        return {
            "initialize": {},
            "account/read": {"account": {"type": self.account}},
            "thread/start": {"thread": {"id": "t"}},
            "turn/start": {"turn": {"id": "u"}},
        }[method]

    async def send(self, message):
        self.sent.append(message)

    async def next_event(self):
        self.started.set()
        if self.block:
            await asyncio.Event().wait()
        assert list(Path(self.cwd).iterdir()) == []
        return self.events.pop(0)


async def test_codex_memory_image_auth_and_schema():
    server = FakeServer()
    answer = await analyze_codex(Settings(), SNAPSHOT, "encoded", server.factory)
    assert answer.text_answer == "42" and server.closed
    assert not Path(server.cwd).exists()
    thread = dict(server.requests)["thread/start"]
    assert thread["ephemeral"] and thread["sandbox"] == "read-only"
    turn = dict(server.requests)["turn/start"]
    assert turn["input"][1] == {"type": "image", "url": "data:image/png;base64,encoded"}
    assert turn["outputSchema"]["additionalProperties"] is False


async def test_codex_requires_chatgpt_not_api():
    server = FakeServer(account="apiKey")
    with pytest.raises(CodexError, match="codex login"):
        await analyze_codex(Settings(), SNAPSHOT, transport_factory=server.factory)
    assert server.closed
    assert "turn/start" not in dict(server.requests)


async def test_codex_validates_final_json():
    server = FakeServer(answer="not JSON")
    with pytest.raises(ValidationError):
        await analyze_codex(Settings(), SNAPSHOT, transport_factory=server.factory)
    assert server.closed


async def test_codex_usage_error():
    server = FakeServer(status="failed")
    with pytest.raises(CodexError, match="лимит подписки"):
        await analyze_codex(Settings(), SNAPSHOT, transport_factory=server.factory)


async def test_codex_cancel_and_cleanup():
    server = FakeServer(block=True)
    task = asyncio.create_task(analyze_codex(Settings(), SNAPSHOT, transport_factory=server.factory))
    await server.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert server.closed and not Path(server.cwd).exists()


async def test_codex_timeout_cleanup():
    server = FakeServer(block=True)
    settings = Settings().model_copy(update={"codex_timeout": 0.01})
    with pytest.raises(CodexError, match="время ожидания"):
        await analyze_codex(settings, SNAPSHOT, transport_factory=server.factory)
    assert server.closed


def test_codex_command_disables_tools_and_preserves_config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('[mcp_servers.mail]\ncommand="example"\n', encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    args = server_command("codex.exe")
    assert 'forced_login_method="chatgpt"' in args
    assert "features.shell_tool=false" in args
    assert "features.apps=false" in args and "features.hooks=false" in args
    assert 'mcp_servers."mail".enabled=false' in args
    assert path.read_text() == '[mcp_servers.mail]\ncommand="example"\n'
    with pytest.raises(CodexError):
        find_codex(str(tmp_path / "missing.exe"))


async def test_server_denies_remote_action_request():
    server = AppServer(Settings(), ".")
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"id":5,"method":"item/commandExecution/requestApproval","params":{}}\n')
    sent = []

    async def send(message):
        sent.append(message)

    server.process = SimpleNamespace(stdout=reader)
    server.send = send
    with pytest.raises(CodexError, match="дополнительное действие"):
        await server.read()
    assert sent[0]["error"]["code"] == -32601
