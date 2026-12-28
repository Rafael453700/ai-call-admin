"""Распознавание речи через faster-whisper (локально, CPU).

Пакет опционален: без faster-whisper модуль импортируется, а transcribe()
поднимает SttError с понятным сообщением — остальное приложение работает.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from app.config import Settings, get_settings

log = logging.getLogger(__name__)

_model = None  # кэш модели: грузится при первом вызове (ленивая загрузка)
_model_lock = threading.Lock()  # защита от двойной загрузки: прогрев на старте + первый запрос

# Подсказка модели для доменной лексики кровельных диалогов
INITIAL_PROMPT = "Кровля, площадь в квадратных метрах, бетон, профлист, дерево, Иван, телефон."

# Температура с fallback: whisper пробует значения, пока сжатие текста не сойдёт
TEMPERATURES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


class SttError(Exception):
    """Ошибка STT: пакет не установлен, файл битый/не декодируется."""


def _get_model(model_size: str):
    """Ленивая загрузка WhisperModel (CPU, int8) с кэшем в _model."""
    global _model
    if _model is not None:
        return _model
    with _model_lock:
        if _model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise SttError("faster-whisper не установлен: pip install faster-whisper") from e
            log.info("Загрузка whisper-модели %s (cpu, int8)...", model_size)
            t0 = time.time()
            # cpu_threads по числу ядер: заметно помогает small/medium на демо
            _model = WhisperModel(
                model_size, device="cpu", compute_type="int8", cpu_threads=os.cpu_count()
            )
            log.info("Whisper-модель %s загружена за %.1f с", model_size, time.time() - t0)
    return _model


def warmup(settings: Settings | None = None) -> None:
    """Предзагрузка модели при старте, чтобы первый запрос не ждал загрузки."""
    _get_model((settings or get_settings()).whisper_model)


def transcribe(audio_path: str, settings: Settings | None = None) -> str:
    """Путь к wav/ogg/mp3 -> текст (strip).

    Пустой/нераспознанный результат -> "" (без исключения).
    Ошибки пакета/декодирования -> SttError.
    """
    s = settings or get_settings()

    # сначала проверяем пакет: без faster-whisper сразу понятная ошибка
    model = _get_model(s.whisper_model)

    if not audio_path or not os.path.exists(audio_path):
        raise SttError(f"Аудиофайл не найден: {audio_path!r}")
    if os.path.getsize(audio_path) == 0:
        log.warning("STT: файл пустой (0 байт): %s", audio_path)
        return ""
    t0 = time.time()
    # small/base/medium для живого демо: greedy beam_size=1 ~в 2 раза быстрее beam_size=5;
    # large-* держим beam_size=5 для офлайн-проверки точности
    fast_model = s.whisper_model in ("tiny", "base", "small", "medium")
    kwargs = {
        "language": s.whisper_language,
        "beam_size": 1 if fast_model else 5,
        "vad_filter": True,
        "condition_on_previous_text": False,
        "temperature": TEMPERATURES,
        "initial_prompt": INITIAL_PROMPT,
    }
    if fast_model:
        kwargs["best_of"] = 1
    try:
        segments, info = model.transcribe(audio_path, **kwargs)
        text = " ".join(seg.text.strip() for seg in segments).strip()
    except TypeError:
        # старая версия faster-whisper без части параметров — повторяем с базовыми
        basic = {
            k: v for k, v in kwargs.items()
            if k not in ("vad_filter", "condition_on_previous_text")
        }
        segments, info = model.transcribe(audio_path, **basic)
        text = " ".join(seg.text.strip() for seg in segments).strip()
    except SttError:
        raise
    except Exception as e:
        raise SttError(f"Ошибка декодирования аудио {audio_path!r}: {e}") from e

    elapsed = time.time() - t0
    if not text:
        log.warning("STT: пустой результат для %s (%.1f с)", audio_path, elapsed)
    else:
        lang = getattr(info, "language", "?")
        log.info("STT: %d символов, %.1f с, язык=%s", len(text), elapsed, lang)
    return text


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)
    path = sys.argv[1] if len(sys.argv) > 1 else "test.wav"
    try:
        print("text:", repr(transcribe(path)))
    except SttError as e:
        print("SttError:", e)