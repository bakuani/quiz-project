import pytest
from pydantic import ValidationError

from quiz_assistant.config import Settings
from quiz_assistant.llm import demo_answer
from quiz_assistant.mapping import map_answers
from quiz_assistant.models import Answer, Rect, Session, State, physical_to_logical


def choice(**changes):
    data = dict(
        question_type="multiple_choice",
        question="Test",
        options=[{"id": "A", "text": "First"}, {"id": "B", "text": "Second"}],
        selected_option_ids=["A", "B"],
        text_answer=None,
        confidence=0.9,
        explanation="Study",
        requires_review=False,
    )
    return Answer(**(data | changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"question_type": "invalid"},
        {"confidence": 1.1},
        {"confidence": float("nan")},
        {"selected_option_ids": ["missing"]},
        {"selected_option_ids": ["A", "A"]},
        {"options": [{"id": "A", "text": "1"}, {"id": "A", "text": "2"}]},
        {"options": []},
        {"selected_option_ids": []},
        {"question": ""},
        {"question_type": "single_choice"},
        {"text_answer": "not allowed"},
        {"confidence": "0.9"},
    ],
)
def test_invalid_answer(changes):
    with pytest.raises(ValidationError):
        choice(**changes)


def test_json():
    answer = choice()
    assert Answer.model_validate_json(answer.model_dump_json()) == answer
    with pytest.raises(ValidationError):
        Answer.model_validate_json("not JSON")


@pytest.mark.parametrize("kind", ["text", "numeric", "long_text"])
def test_text(kind):
    result = choice(question_type=kind, options=[], selected_option_ids=[], text_answer="Текст\n42 😊")
    assert result.text_answer.endswith("😊")
    with pytest.raises(ValidationError):
        choice(question_type=kind, options=[], selected_option_ids=[], text_answer=" ")


def test_single_multiple():
    assert len(choice().selected_option_ids) == 2
    assert choice(question_type="single_choice", selected_option_ids=["A"]).selected_option_ids == ["A"]


def test_review():
    assert choice(question_type="matching").requires_review


@pytest.mark.parametrize(
    "point, expected", [((0, 0), True), ((9, 9), True), ((10, 5), False), ((-1, 1), False)]
)
def test_hit(point, expected):
    assert Rect(0, 0, 10, 10).contains(*point) is expected


@pytest.mark.parametrize("scale", [1, 1.25, 1.5, 2])
def test_dpi(scale):
    assert physical_to_logical(-1920 + int(100 * scale), int(80 * scale), (-1920, 0), (-1536, 0), scale) == (
        -1436,
        80,
    )


def test_mapping_unique_and_missing():
    nodes = [{"name": "First", "kind": "CheckBoxControl", "rect": [10, 10, 80, 30]}]
    regions = map_answers(choice(), nodes, Rect(0, 0, 200, 200))
    assert len(regions) == 1 and regions[0].selected_by_model
    assert map_answers(choice(), nodes * 2, Rect(0, 0, 200, 200)) == []
    assert map_answers(choice(), nodes, Rect(30, 0, 200, 200)) == []


def test_state_generation_cancellation():
    session = Session()
    old = session.reset(State.CAPTURING)
    assert session.transition(old, State.ANALYZING)
    new = session.reset(State.CAPTURING)
    assert not session.transition(old, State.READY, choice())
    assert session.answer is None
    assert not session.transition(new, State.READY, choice())
    assert session.transition(new, State.ANALYZING)
    assert session.transition(new, State.READY, choice())
    assert session.transition(new, State.STALE)


def test_config_validation():
    with pytest.raises(ValidationError):
        Settings(base_url="http://example.com")
    with pytest.raises(ValidationError):
        Settings(ready_color="bad")
    assert Settings(base_url="http://localhost:8000/v1")
    assert Settings().result_ttl_seconds == 300
    with pytest.raises(ValidationError):
        Settings(result_ttl_seconds=0)


def test_demo_offline():
    snapshot = {"nodes": [{"name": "DEMO-TEXT", "kind": "TextControl"}]}
    answer = demo_answer(snapshot)
    assert "HTTP" in answer.text_answer
    with pytest.raises(ValueError):
        demo_answer({"nodes": []})


def test_normalization_opt_in():
    nodes = [{"name": " FIRST ", "kind": "RadioButtonControl", "rect": [0, 0, 50, 20]}]
    assert map_answers(choice(), nodes, Rect(0, 0, 100, 100)) == []
    assert len(map_answers(choice(), nodes, Rect(0, 0, 100, 100), "normalized")) == 1


def test_uia_label_is_part_of_answer_region():
    nodes = [
        {
            "name": "First",
            "kind": "RadioButtonControl",
            "rect": [10, 10, 14, 14],
            "label": {"name": "First", "rect": [30, 8, 100, 20]},
        }
    ]
    regions = map_answers(choice(), nodes, Rect(0, 0, 200, 200))
    assert len(regions) == 1
    assert regions[0].rect.contains(100, 18)  # Pointer over the label, outside the tiny radio.


@pytest.mark.parametrize(
    "label",
    [
        {"name": "Other", "rect": [30, 8, 100, 20]},
        {"name": "First", "rect": [30, 80, 100, 20]},
        {"name": "First", "rect": [130, 8, 100, 20]},
    ],
)
def test_label_mapping_does_not_guess(label):
    nodes = [{"name": "First", "kind": "RadioButtonControl", "rect": [10, 10, 14, 14], "label": label}]
    regions = map_answers(choice(), nodes, Rect(0, 0, 300, 200))
    assert regions[0].rect == Rect(10, 10, 14, 14)


def test_custom_button_answers_require_unique_exact_name():
    nodes = [{"name": "First", "kind": "ButtonControl", "rect": [10, 10, 120, 30]}]
    regions = map_answers(choice(), nodes, Rect(0, 0, 300, 200))
    assert len(regions) == 1 and regions[0].selected_by_model
    assert map_answers(choice(), nodes * 2, Rect(0, 0, 300, 200)) == []
    nodes[0]["name"] = "First extra"
    assert map_answers(choice(), nodes, Rect(0, 0, 300, 200)) == []


def test_review_reasons_distinguish_geometry_from_model_uncertainty():
    from quiz_assistant.mapping import answer_summary, review_reasons

    answer = choice()
    reasons = review_reasons(answer, [{"name": "test"}], [], 0.8)
    assert len(reasons) == 1 and "A, B" in reasons[0]
    assert "First" in answer_summary(answer)
    answer.requires_review = True
    answer.confidence = 0.5
    assert len(review_reasons(answer, [], [], 0.8)) == 4
