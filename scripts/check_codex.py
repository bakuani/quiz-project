"""One real Codex request using a synthetic study question, never the user's screen."""

import asyncio
import base64
from io import BytesIO

from PIL import Image, ImageDraw

from quiz_assistant.codex_client import analyze_codex
from quiz_assistant.config import load_settings


async def main():
    settings = load_settings().model_copy(update={"demo": False, "provider": "codex"})
    image = Image.new("RGB", (500, 160), "white")
    draw = ImageDraw.Draw(image)
    draw.text((20, 35), "What is 6 x 7?", fill="black", font_size=32)
    draw.text((20, 95), "Give a numeric answer.", fill="black", font_size=24)
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    snapshot = {
        "point": [30, 50],
        "rect": [0, 0, 500, 160],
        "nodes": [
            {
                "name": "Read the study question in the attached image.",
                "kind": "ImageControl",
                "rect": [0, 0, 500, 160],
                "id": "synthetic-image",
            }
        ],
    }
    answer = await analyze_codex(settings, snapshot, base64.b64encode(buffer.getvalue()).decode())
    success = answer.text_answer is not None and answer.text_answer.strip() == "42"
    print(
        {
            "success": success,
            "question_type": answer.question_type,
            "answer": answer.text_answer,
            "requires_review": answer.requires_review,
        }
    )
    if not success:
        print("Synthetic check explanation:", answer.explanation)
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
