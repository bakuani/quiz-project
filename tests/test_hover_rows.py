from types import SimpleNamespace

from quiz_assistant.config import Settings
from quiz_assistant.mapping import hover_notice, map_answers
from quiz_assistant.models import Answer, Rect, Session, State


def http_answer():
    return Answer(
        question_type="multiple_choice",
        question="Safe HTTP methods?",
        options=[{"id": x, "text": x} for x in ["HEAD", "GET", "PUT", "DELETE"]],
        selected_option_ids=["HEAD", "GET"],
        text_answer=None,
        confidence=0.1,
        explanation="HEAD and GET",
        requires_review=True,
    )


def rows():
    return [
        {
            "id": text,
            "name": text,
            "kind": "TextControl",
            "rect": [80, 150 + 58 * i, 90, 24],
            "ancestors": [
                {"id": "question", "kind": "GroupControl", "rect": [0, 0, 940, 460]},
                {"id": str(i), "kind": "PaneControl", "rect": [10, 140 + 58 * i, 920, 58]},
            ],
        }
        for i, text in enumerate(["HEAD", "GET", "PUT", "DELETE"])
    ]


def test_static_text_rows_highlight_entire_option():
    regions = map_answers(http_answer(), rows(), Rect(0, 0, 940, 460))
    assert len(regions) == 4
    for region in regions:
        assert region.rect.width == 920
        assert region.rect.contains(35, region.rect.y + 20)  # Circle, outside text.
        assert region.rect.contains(650, region.rect.y + 20)  # Far end of hovered row.
    assert {r.option_id for r in regions if r.selected_by_model} == {"HEAD", "GET"}


def test_rows_never_expand_into_other_options():
    nodes = rows()
    for n in nodes:
        n["ancestors"] = [{"rect": [0, 140, 940, 240], "kind": "PaneControl", "id": "all"}]
    regions = map_answers(http_answer(), nodes, Rect(0, 0, 940, 460))
    assert all(r.rect.width == 90 for r in regions)


def test_duplicate_static_text_is_not_guessed():
    nodes = rows()
    nodes.append(nodes[0] | {"rect": [80, 410, 90, 24]})
    assert "HEAD" not in {r.option_id for r in map_answers(http_answer(), nodes, Rect(0, 0, 940, 460))}


def test_model_review_does_not_make_answer_an_error():
    from quiz_assistant.controller import Controller

    session = Session()
    generation = session.reset(State.CAPTURING)
    session.transition(generation, State.ANALYZING)
    flashes = []
    owner = SimpleNamespace(
        closing=False,
        session=session,
        settings=Settings(),
        overlay=SimpleNamespace(flash=lambda *a, **kw: flashes.append((a, kw))),
        update_status=lambda: None,
    )
    Controller.receive(
        owner, generation, "result", ({"nodes": rows(), "rect": [0, 0, 940, 460]}, http_answer())
    )
    assert owner.session.state == State.READY
    assert owner.last_review == ""
    assert flashes[0][0][0] == owner.settings.ready_color
    assert flashes[0][1]["text"] == ""
    assert flashes[0][1]["symbol"] == ""


def test_missing_geometry_is_a_separate_notice():
    answer = http_answer()
    assert "подсветка недоступна" in hover_notice(answer, [])
    assert "провер" not in hover_notice(answer, [])


def test_real_widget_one_pixel_overlap_keeps_both_choices():
    answer = Answer(
        question_type="single_choice",
        question="SOAP",
        options=[{"id": "yes", "text": "Yes"}, {"id": "no", "text": "No"}],
        selected_option_ids=["yes"],
        text_answer=None,
        confidence=1.0,
        explanation="",
        requires_review=False,
    )
    nodes = [
        {"kind": "ButtonControl", "name": "Yes", "rect": [672, 460, 939, 59]},
        {"kind": "ButtonControl", "name": "No", "rect": [672, 518, 939, 58]},
    ]
    regions = map_answers(answer, nodes, Rect(661, 109, 961, 681))
    assert len(regions) == 2
    assert regions[0].rect.contains(1000, 490)
    assert regions[0].rect.intersect(regions[1].rect) is None
    nodes[0]["rect"][3] = 75
    assert map_answers(answer, nodes, Rect(661, 109, 961, 681)) == []


def test_multi_refresh_keeps_selected_rows_and_rejects_new_question():
    from quiz_assistant.mapping import same_question

    title = {"kind": "TextControl", "name": "Safe HTTP methods?"}
    original = {"hwnd": 123, "nodes": [title, *rows()], "signature": "a"}
    nodes = rows()
    nodes[0]["name"] = "✓ HEAD"
    nodes[1]["id"] = "new-id"
    fresh = dict(original, signature="b", nodes=[title, *nodes, {"name": "Next", "kind": "ButtonControl"}])
    assert same_question(original, fresh, http_answer())
    assert sum(r.selected_by_model for r in map_answers(http_answer(), nodes, Rect(0, 0, 940, 460))) == 2
    fresh["nodes"][0] = dict(title, name="Unsafe HTTP methods?")
    assert not same_question(original, fresh, http_answer())
    fresh["nodes"][0] = title
    nodes[2]["name"] = "POST"
    assert not same_question(original, fresh, http_answer())
