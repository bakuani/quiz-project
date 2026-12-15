import json
import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator


def config_path():
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AIQuizAssistant" / "settings.json"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    demo: bool = True
    provider: str = "api"
    codex_path: str = ""
    codex_model: str = ""
    codex_timeout: float = Field(default=120, ge=10, le=300)
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4.1-mini"
    timeout: float = Field(default=30, ge=2, le=120)
    retries: int = Field(default=2, ge=0, le=4)
    image_enabled: bool = True
    image_max_edge: int = Field(default=1400, ge=256, le=2048)
    instructions: str = Field(default="", max_length=4000)
    mapping_mode: str = "exact"
    confidence_threshold: float = Field(default=0.8, ge=0, le=1)
    result_ttl_seconds: float = Field(default=300, ge=30, le=1800)
    opacity: float = Field(default=0.28, ge=0.05, le=1)
    indicator_size: int = Field(default=8, ge=6, le=80)
    ready_color: str = "#7aaac4"
    match_color: str = "#72a482"
    error_color: str = "#c58a76"
    autostart: bool = False
    hotkeys: dict[str, str] = Field(
        default_factory=lambda: {
            "analyze": "NUMPAD1",
            "mode": "NUMPAD2",
            "reset": "NUMPAD3",
            "paste": "CTRL+SHIFT+V",
            "toggle": "CTRL+SHIFT+F12",
            "corner1": "CTRL+SHIFT+F8",
            "corner2": "CTRL+SHIFT+F9",
            "selection": "NUMPAD4",
            "copy": "NUMPAD5",
            "choices": "NUMPAD6",
        }
    )

    @field_validator("hotkeys")
    @classmethod
    def commands(cls, value):
        for name, default in (("selection", "NUMPAD4"), ("copy", "NUMPAD5"), ("choices", "NUMPAD6")):
            if name not in value:
                value[name] = "CTRL+SHIFT+" + default if default in value.values() else default
        if set(value) != {
            "analyze",
            "mode",
            "reset",
            "paste",
            "toggle",
            "corner1",
            "corner2",
            "selection",
            "copy",
            "choices",
        }:
            raise ValueError("All hotkey commands must be configured")
        return value

    @field_validator("provider")
    @classmethod
    def provider_name(cls, value):
        if value not in {"api", "codex", "local"}:
            raise ValueError("provider: api, codex or local")
        return value

    @field_validator("base_url")
    @classmethod
    def url(cls, value):
        from urllib.parse import urlparse

        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError("Expected an HTTP(S) API URL without credentials")
        if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Remote APIs require HTTPS")
        return value

    @field_validator("mapping_mode")
    @classmethod
    def mapping(cls, value):
        if value not in {"exact", "normalized"}:
            raise ValueError("mapping_mode: exact or normalized")
        return value

    @field_validator("ready_color", "match_color", "error_color")
    @classmethod
    def color(cls, value):
        import re

        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError("Expected #RRGGBB")
        return value


def load_settings():
    load_dotenv()
    path = config_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for env, name in [("QUIZ_BASE_URL", "base_url"), ("QUIZ_MODEL", "model")]:
        if os.getenv(env):
            data[name] = os.environ[env]
    return Settings.model_validate(data)


def save_settings(settings):
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
    temp.replace(path)


def api_key():
    import keyring

    return os.getenv("QUIZ_API_KEY") or keyring.get_password("AIQuizAssistant", "api") or ""
