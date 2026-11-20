from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    def contains(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height

    def intersect(self, other: "Rect") -> "Rect | None":
        x, y = max(self.x, other.x), max(self.y, other.y)
        r, b = (
            min(self.x + self.width, other.x + other.width),
            min(self.y + self.height, other.y + other.height),
        )
        return Rect(x, y, r - x, b - y) if r > x and b > y else None


def physical_to_logical(
    x: int, y: int, physical_origin: tuple[int, int], logical_origin: tuple[int, int], scale: float
) -> tuple[float, float]:
    if scale <= 0:
        raise ValueError("DPI scale must be positive")
    return (
        logical_origin[0] + (x - physical_origin[0]) / scale,
        logical_origin[1] + (y - physical_origin[1]) / scale,
    )


class Option(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=4000)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question_type: Literal[
        "single_choice",
        "multiple_choice",
        "dropdown",
        "text",
        "numeric",
        "long_text",
        "matching",
        "table",
        "combined",
        "unsupported",
    ]
    question: str = Field(min_length=1, max_length=16000)
    options: list[Option] = Field(max_length=100)
    selected_option_ids: list[str] = Field(max_length=100)
    text_answer: str | None = Field(max_length=32000)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)
    explanation: str = Field(max_length=8000)
    requires_review: bool

    @model_validator(mode="after")
    def consistent(self):
        ids = [o.id for o in self.options]
        chosen = self.selected_option_ids
        if len(ids) != len(set(ids)) or len(chosen) != len(set(chosen)):
            raise ValueError("Duplicate option IDs")
        if not set(chosen) <= set(ids):
            raise ValueError("Unknown selected option")
        if self.question_type in {"single_choice", "dropdown", "multiple_choice"}:
            if not self.options or not chosen:
                raise ValueError("Choice answer requires options and selection")
            if self.question_type != "multiple_choice" and len(chosen) != 1:
                raise ValueError("Single choice requires one selection")
            if self.text_answer is not None:
                raise ValueError("Choice answer must not contain text_answer")
        elif self.question_type in {"text", "numeric", "long_text"}:
            if not self.text_answer or not self.text_answer.strip() or self.options or chosen:
                raise ValueError("Text answer requires nonempty text and no options")
        else:
            self.requires_review = True
        return self


class State(StrEnum):
    IDLE = "IDLE"
    CAPTURING = "CAPTURING"
    ANALYZING = "ANALYZING"
    READY = "READY"
    ERROR = "ERROR"
    STALE = "STALE"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class Session:
    """Owned exclusively by the GUI thread; workers return generation-tagged messages."""

    def __init__(self):
        self.generation = 0
        self.state = State.IDLE
        self.answer: Answer | None = None

    def reset(self, state=State.IDLE):
        self.generation += 1
        self.answer = None
        self.state = state
        return self.generation

    def transition(self, generation: int, state: State, answer: Answer | None = None) -> bool:
        if generation != self.generation:
            return False
        allowed = {
            State.CAPTURING: {State.ANALYZING, State.ERROR, State.STALE},
            State.ANALYZING: {State.READY, State.NEEDS_REVIEW, State.ERROR, State.STALE},
            State.READY: {State.STALE, State.ERROR},
            State.NEEDS_REVIEW: {State.STALE, State.ERROR},
        }
        if state not in allowed.get(self.state, set()):
            return False
        self.state, self.answer = state, answer if answer is not None else self.answer
        return True
