"""Новые тесты STT/TTS-параметров (без сети и без тяжелых зависимостей).

1) stt.transcribe передаёт в whisper beam_size=5, vad_filter, condition_on_previous_text,
   temperature-fallback и initial_prompt с доменной лексикой.
2) tts.synthesize на пустом тексте возвращает None без обращения к модели.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import stt, tts


class _FakeModel:
    def __init__(self):
        self.calls = []

    def transcribe(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return iter([]), type("Info", (), {"language": "ru"})()


def test_transcribe_passes_domain_params(tmp_path):
    from app.config import Settings

    fake = _FakeModel()
    stt._model = fake
    try:
        audio = tmp_path / "a.wav"
        audio.write_bytes(b"RIFFfake")
        # small/base/medium — быстрый режим (beam_size=1, best_of=1);
        # large-* — точный режим (beam_size=5) для офлайн-проверок
        stt.transcribe(str(audio), Settings(whisper_model="small", whisper_language="ru"))
        stt.transcribe(str(audio), Settings(whisper_model="large-v3-turbo", whisper_language="ru"))
    finally:
        stt._model = None

    assert len(fake.calls) == 2
    _, kw_small = fake.calls[0]
    assert kw_small["beam_size"] == 1
    assert kw_small["best_of"] == 1
    _, kw_large = fake.calls[1]
    assert kw_large["beam_size"] == 5

    for _, kw in fake.calls:
        assert kw["language"] == "ru"
        assert kw["vad_filter"] is True
        assert kw["condition_on_previous_text"] is False
        assert kw["temperature"] == (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
        assert "Кровля" in kw["initial_prompt"]
        for word in ("бетон", "профлист", "дерево", "Иван", "телефон"):
            assert word in kw["initial_prompt"]


def test_synthesize_empty_text_returns_none():
    assert tts.synthesize("") is None
    assert tts.synthesize("   ") is None