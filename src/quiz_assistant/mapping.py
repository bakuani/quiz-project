import re
import unicodedata
from dataclasses import dataclass, replace

from .models import Answer, Rect


@dataclass(frozen=True)
class AnswerRegion:
    option_id: str
    text: str
    rect: Rect
    selected_by_model: bool
    mapping_confidence: float


def normalize(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().casefold()


def choice_label(text):
    # A widget may add a leading status icon to its accessible name after selection.
    return re.sub(r"^[✓✔☑☐]\s+", "", text.strip())


def map_answers(answer: Answer, nodes: list[dict], crop: Rect, mode="exact") -> list[AnswerRegion]:
    regions = []

    def same(a, b):
        a, b = choice_label(a), choice_label(b)
        return a == b if mode == "exact" else normalize(a) == normalize(b)

    option_nodes = {o.id: [n for n in nodes if same(n["name"], o.text)] for o in answer.options}
    for option in answer.options:

        def equal(text):
            return same(text, option.text)

        # A model ID alone is never trusted. Require exact text plus a unique UIA control.
        matches = [
            n
            for n in nodes
            if equal(n["name"])
            and n["kind"] in {"RadioButtonControl", "CheckBoxControl", "ListItemControl", "ButtonControl"}
        ]
        if not matches:
            # Custom quiz widgets often expose the option only as StaticText.
            matches = [n for n in option_nodes[option.id] if n["kind"] in {"TextControl", "HyperlinkControl"}]
            # Nested accessibility representations of the same text are one anchor.
            matches = [
                n
                for i, n in enumerate(matches)
                if not any(n["rect"] == other["rect"] for other in matches[:i])
            ]
            if not matches:
                matches = [
                    n
                    for n in option_nodes[option.id]
                    if n["kind"] in {"CustomControl", "GroupControl", "PaneControl"}
                    and 0 < n["rect"][3] <= 96
                ]
        if len(matches) != 1:
            continue
        node = matches[0]
        rect = Rect(*node["rect"])
        if rect.width <= 0 or rect.height <= 0 or rect.intersect(crop) != rect:
            continue
        anchor = rect
        rows = []
        for parent in node.get("ancestors", []):
            row = Rect(*parent["rect"])
            if (
                row.width < anchor.width
                or row.height < anchor.height
                or row.height > max(96, anchor.height * 3)
                or row.intersect(crop) != row
                or row.intersect(anchor) != anchor
            ):
                continue
            # Never expand over another choice, even if a wrapper looks clickable.
            if any(
                (overlap := Rect(*other["rect"]).intersect(row)) and overlap.height > 2
                for oid, candidates in option_nodes.items()
                if oid != option.id
                for other in candidates
            ):
                continue
            rows.append(row)
        if rows:
            rect = max(rows, key=lambda r: r.width * r.height)
        label = node.get("label")
        if label and equal(label["name"]):
            label_rect = Rect(*label["rect"])
            vertical_overlap = min(rect.y + rect.height, label_rect.y + label_rect.height) > max(
                rect.y, label_rect.y
            )
            gap = max(0, label_rect.x - (rect.x + rect.width), rect.x - (label_rect.x + label_rect.width))
            if (
                vertical_overlap
                and gap <= 64
                and label_rect.width > 0
                and label_rect.height > 0
                and label_rect.intersect(crop) == label_rect
            ):
                left, top = min(rect.x, label_rect.x), min(rect.y, label_rect.y)
                rect = Rect(
                    left,
                    top,
                    max(rect.x + rect.width, label_rect.x + label_rect.width) - left,
                    max(rect.y + rect.height, label_rect.y + label_rect.height) - top,
                )
        regions.append(
            AnswerRegion(option.id, option.text, rect, option.id in answer.selected_option_ids, 1.0)
        )
    # Browser UIA rounding can make adjacent rows overlap by 1–2 physical pixels.
    # Split only that shared border; larger overlaps remain ambiguous.
    regions = sorted(regions, key=lambda r: r.rect.y)
    for i in range(len(regions) - 1):
        upper, lower = regions[i], regions[i + 1]
        overlap = upper.rect.intersect(lower.rect)
        if overlap and overlap.height <= 2 and upper.rect.y < lower.rect.y:
            border = (upper.rect.y + upper.rect.height + lower.rect.y) // 2
            regions[i] = replace(
                upper, rect=Rect(upper.rect.x, upper.rect.y, upper.rect.width, border - upper.rect.y)
            )
            regions[i + 1] = replace(
                lower,
                rect=Rect(lower.rect.x, border, lower.rect.width, lower.rect.y + lower.rect.height - border),
            )
    return [r for r in regions if not any(r != other and r.rect.intersect(other.rect) for other in regions)]


def review_reasons(answer, nodes, regions, threshold):
    reasons = []
    if answer.requires_review:
        reasons.append("Модель просит проверить ответ")
    if answer.confidence < threshold:
        reasons.append(f"Низкая оценка уверенности модели: {answer.confidence:.2f}")
    if not nodes:
        reasons.append("Браузер не предоставил элементы страницы")
    mapped = {r.option_id for r in regions}
    missing = [option for option in answer.selected_option_ids if option not in mapped]
    if missing:
        reasons.append("Не найдены координаты вариантов: " + ", ".join(missing))
    return reasons


def answer_summary(answer):
    selected = set(answer.selected_option_ids)
    choices = [(f"{o.id}: " if len(o.id) <= 4 else "") + o.text for o in answer.options if o.id in selected]
    text = "; ".join(choices) or answer.text_answer or answer.explanation
    return " ".join(text.split())


def hover_notice(answer, regions):
    mapped = {r.option_id for r in regions}
    missing = [oid for oid in answer.selected_option_ids if oid not in mapped]
    return "Ответ получен; подсветка недоступна для: " + ", ".join(missing) if missing else ""


def same_question(original, fresh, answer):
    """Permit layout and action button changes only with stable question evidence."""
    if original["hwnd"] != fresh["hwnd"]:
        return False
    if original["signature"] == fresh["signature"]:
        return True
    options = {choice_label(o.text) for o in answer.options}

    def evidence(snapshot):
        title, choices, editors = [], set(), set()
        for node in snapshot["nodes"]:
            name = choice_label(node["name"])
            if node.get("editor"):
                editors.add(node["id"])
            elif name in options:
                choices.add(name)
            elif (
                not choices
                and not editors
                and name
                and node["kind"] in {"TextControl", "GroupControl", "HeaderControl", "HyperlinkControl"}
            ):
                title.append(name)
        return title, choices, editors

    old = evidence(original)
    if not old[0] or old != evidence(fresh):
        return False
    if answer.text_answer:
        return bool(old[2])
    return bool(options) and old[1] == options
