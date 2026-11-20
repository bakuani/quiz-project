"""Codex App Server over stdio; ChatGPT auth, ephemeral threads, in-memory images."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections import deque
from pathlib import Path

from .llm import SYSTEM
from .models import Answer


class CodexError(RuntimeError):
    pass


def find_codex(configured=""):
    if configured:
        path = Path(configured).expanduser()
        if path.is_file() and path.suffix.lower() == ".exe":
            return str(path.resolve())
        raise CodexError("Codex: проверьте путь codex_path к codex.exe")
    path = shutil.which("codex.exe" if sys.platform == "win32" else "codex")
    if path:
        return path
    candidates = []
    for directory in (Path.home() / ".vscode/extensions", Path.home() / ".vscode-insiders/extensions"):
        candidates.extend(directory.glob("openai.chatgpt-*/bin/windows-x86_64/codex.exe"))
    if candidates:
        return str(max(candidates, key=lambda p: p.stat().st_mtime))
    raise CodexError("Codex не найден. Установите Codex CLI или укажите codex_path в настройках")


def server_command(executable):
    args = [executable, "app-server", "--listen", "stdio://"]
    config = {
        "forced_login_method": "chatgpt",
        "model_provider": "openai",
        "approval_policy": "never",
        "sandbox_mode": "read-only",
        "web_search": "disabled",
        "project_doc_max_bytes": 0,
        "history.persistence": "none",
        "analytics.enabled": False,
        "features.shell_tool": False,
        "features.hooks": False,
        "features.apps": False,
        "features.plugins": False,
        "features.remote_plugin": False,
        "features.browser_use": False,
        "features.browser_use_external": False,
        "features.computer_use": False,
        "features.image_generation": False,
        "features.view_image": False,
        "features.multi_agent": False,
        "features.multi_agent_v2": False,
        "features.code_mode": False,
        "features.code_mode_host": False,
        "features.skill_search": False,
        "features.skill_mcp_dependency_install": False,
        "features.skip_host_skill_discovery": True,
        "apps._default.enabled": False,
    }
    # Keep existing authentication; do not copy/read auth tokens or change global config.
    # Disable explicitly configured MCP endpoints as well as plugin-provided tools.
    home = Path(os.getenv("CODEX_HOME", str(Path.home() / ".codex")))
    try:
        user_config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        user_config = {}
    except (OSError, ValueError):
        raise CodexError("Codex: не удалось прочитать конфигурацию для отключения инструментов") from None
    for name in user_config.get("mcp_servers", {}):
        config[f"mcp_servers.{json.dumps(name)}.enabled"] = False
    for key, value in config.items():
        args.extend(["-c", f"{key}={json.dumps(value)}"])
    return args


class AppServer:
    def __init__(self, settings, cwd):
        self.settings, self.cwd = settings, cwd
        self.process = None
        self.counter = 0
        self.pending = deque()

    async def __aenter__(self):
        env = dict(os.environ)
        for name in ("OPENAI_API_KEY", "QUIZ_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
            env.pop(name, None)
        env["RUST_LOG"] = "off"
        self.process = await asyncio.create_subprocess_exec(
            *server_command(find_codex(self.settings.codex_path)),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.cwd,
            env=env,
            limit=8 * 1024 * 1024,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def close(self):
        process = self.process
        if not process:
            return
        if process.returncode is None:
            if sys.platform == "win32":
                # Kill this owned process tree, including any Codex runtime helpers.
                killer = await asyncio.create_subprocess_exec(
                    "taskkill",
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                try:
                    await asyncio.wait_for(killer.wait(), 5)
                except TimeoutError:
                    killer.kill()
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        if process.stdin:
            process.stdin.close()
        # Drain unread notifications as well: a full stdout pipe must not stall shutdown.
        try:
            await asyncio.wait_for(process.communicate(), 5)
        except TimeoutError:
            raise CodexError("Codex: не удалось завершить локальный процесс за отведённое время") from None

    async def send(self, message):
        self.process.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
        await self.process.stdin.drain()

    async def read(self):
        line = await self.process.stdout.readline()
        if not line:
            raise CodexError("Codex завершился. Проверьте версию CLI и вход через ChatGPT")
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise CodexError("Codex вернул некорректное сообщение протокола") from None
        if "method" in message and "id" in message:
            await self.send({"id": message["id"], "error": {"code": -32601, "message": "Tools disabled"}})
            raise CodexError("Codex запросил дополнительное действие; анализ остановлен")
        return message

    async def request(self, method, params):
        self.counter += 1
        request_id = self.counter
        await self.send({"id": request_id, "method": method, "params": params})
        while True:
            message = await self.read()
            if message.get("id") == request_id:
                if "error" in message:
                    raise CodexError(f"Codex: не выполнен {method}. Проверьте вход, модель и версию CLI")
                return message.get("result", {})
            self.pending.append(message)

    async def next_event(self):
        return self.pending.popleft() if self.pending else await self.read()


def turn_error(turn):
    error = turn.get("error") or {}
    info = error.get("codexErrorInfo")
    code = info if isinstance(info, str) else ""
    if code in {"usageLimitExceeded", "rateLimitExceeded"}:
        return CodexError("Codex: достигнут лимит подписки. Дождитесь восстановления лимита")
    return CodexError("Codex не завершил анализ. Проверьте доступ к модели и лимиты подписки")


async def analyze_codex(settings, snapshot, image=None, transport_factory=AppServer):
    # The directory contains no question data and supplies no repository context.
    with tempfile.TemporaryDirectory(prefix="aiquiz-codex-", ignore_cleanup_errors=True) as cwd:
        async with transport_factory(settings, cwd) as server:
            try:
                async with asyncio.timeout(settings.codex_timeout):
                    await server.request(
                        "initialize",
                        {
                            "clientInfo": {"name": "ai_quiz_assistant", "version": "0.1.0"},
                            "capabilities": {"experimentalApi": True},
                        },
                    )
                    await server.send({"method": "initialized", "params": {}})
                    account = await server.request("account/read", {"refreshToken": False})
                    if (account.get("account") or {}).get("type") != "chatgpt":
                        raise CodexError("Codex: выполните codex login и войдите через ChatGPT")
                    thread = await server.request(
                        "thread/start",
                        {
                            "cwd": cwd,
                            "model": settings.codex_model or None,
                            "modelProvider": "openai",
                            "approvalPolicy": "never",
                            "sandbox": "read-only",
                            "ephemeral": True,
                            "baseInstructions": SYSTEM,
                            "developerInstructions": "Return only the requested JSON. Do not use any tools, skills, files, or external services.\n"
                            + settings.instructions,
                        },
                    )
                    thread_id = thread["thread"]["id"]
                    content = [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {
                                    "cursor": snapshot["point"],
                                    "crop": snapshot["rect"],
                                    "elements": snapshot["nodes"],
                                },
                                ensure_ascii=False,
                            ),
                        }
                    ]
                    if image:
                        content.append({"type": "image", "url": "data:image/png;base64," + image})
                    started = await server.request(
                        "turn/start",
                        {"threadId": thread_id, "input": content, "outputSchema": Answer.model_json_schema()},
                    )
                    turn_id = started["turn"]["id"]
                    answers = {}
                    while True:
                        event = await server.next_event()
                        method, params = event.get("method"), event.get("params", {})
                        if params.get("threadId") not in {None, thread_id}:
                            continue
                        if params.get("turnId") not in {None, turn_id}:
                            continue
                        if method == "item/completed":
                            item = params.get("item", {})
                            if item.get("type") == "agentMessage":
                                answers[item.get("id", "answer")] = item.get("text", "")
                        elif method == "turn/completed":
                            turn = params.get("turn", {})
                            if turn.get("status") != "completed":
                                raise turn_error(turn)
                            for item in turn.get("items", []):
                                if item.get("type") == "agentMessage":
                                    answers[item.get("id", "answer")] = item.get("text", "")
                            if not answers:
                                raise CodexError("Codex не вернул ответ")
                            return Answer.model_validate_json(list(answers.values())[-1])
                        elif method == "error" and not params.get("willRetry", False):
                            raise turn_error({"error": params.get("error")})
            except TimeoutError:
                raise CodexError("Codex: превышено время ожидания; запрос остановлен") from None
            except (BrokenPipeError, ConnectionResetError):
                raise CodexError("Codex: соединение с локальным процессом прервано") from None
