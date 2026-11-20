import base64
from io import BytesIO

import pytest
from PIL import Image

from quiz_assistant.automation import capture_image
from quiz_assistant.models import Rect


def test_capture_crop_resize_in_memory(monkeypatch):
    import mss

    image = Image.new("RGB", (200, 100), "white")
    image.paste("blue", (0, 0, 100, 100))
    calls = []

    class FakeMSS:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def grab(self, region):
            calls.append(region)
            return type("Shot", (), {"size": image.size, "rgb": image.tobytes()})()

    monkeypatch.setattr(mss, "mss", FakeMSS)
    encoded = capture_image(Rect(-200, 40, 200, 100), 100)
    result = Image.open(BytesIO(base64.b64decode(encoded)))
    assert result.size == (100, 50)
    assert calls == [{"left": -200, "top": 40, "width": 200, "height": 100}]


def test_blank_capture_rejected(monkeypatch):
    import mss

    class FakeMSS:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def grab(self, region):
            return type("Shot", (), {"size": (20, 20), "rgb": b"\0" * 1200})()

    monkeypatch.setattr(mss, "mss", FakeMSS)
    with pytest.raises(RuntimeError, match="blank or protected"):
        capture_image(Rect(0, 0, 20, 20), 100)
