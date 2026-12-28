"""Синтез речи: Silero TTS локально (бесплатно), edge-tts — сетевой fallback.

Опционально: без torch или файла модели synthesize() пробует edge-tts
(нужен интернет), и если и его нет — возвращает None с WARNING:
текстовый режим приложения при этом работает.
Голос: TTS_VOICE (aidar|baya|eugene|ksenia|xenia), модель — TTS_MODEL_PATH
(.pt-файл Silero v3_7ru; по умолчанию <проект>/models/v3_7ru.pt).
"""

from __future__ import annotations

import logging
import os
import threading
import wave
from uuid import uuid4

from app.config import Settings, get_settings

log = logging.getLogger(__name__)

_model = None  # кэш загруженной модели (ленивая загрузка)
_model_lock = threading.Lock()  # защита от двойной загрузки: прогрев на старте + первый запрос
_tts_cache: dict[str, str] = {}  # текст -> путь к wav (шаблонные фразы предсинтезируются при старте)

# edge-tts (Microsoft, бесплатно, но нужен интернет): русские голоса
_EDGE_MALE = "ru-RU-DmitryNeural"
_EDGE_FEMALE = "ru-RU-SvetlanaNeural"


def _edge_voice(voice: str) -> str:
    return _EDGE_MALE if voice in ("aidar", "eugene") else _EDGE_FEMALE


def _synthesize_edge(text: str, s: Settings, out_dir: str) -> str | None:
    """Fallback без Silero: edge-tts -> mp3. Нет пакета/интернета/ошибка -> None."""
    try:
        import asyncio

        import edge_tts
    except ImportError:
        return None
    try:
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f"tts_{uuid4().hex[:8]}.mp3")
        asyncio.run(
            edge_tts.Communicate(text, _edge_voice(s.tts_voice)).save(out_path)
        )
        if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
            log.warning("edge-tts: пустой результат синтеза")
            return None
    except Exception as e:
        log.warning("edge-tts: синтез не удался: %s", e)
        return None
    log.info("TTS (edge-tts fallback): %d символов -> %s", len(text), out_path)
    _tts_cache[text] = out_path
    return out_path


def _load_model(settings: Settings):
    """Ленивая загрузка Silero-модели из TTS_MODEL_PATH. Бросает RuntimeError при недоступности.

    Формат v3_7ru.pt — torch.package-архив (PackageImporter.load_pickle);
    старые .pt-модели грузятся обычным torch.load.
    """
    global _model
    if _model is not None:
        return _model
    with _model_lock:
        if _model is not None:
            return _model
        try:
            import torch
        except ImportError as e:
            raise RuntimeError("torch не установлен (опциональная зависимость TTS)") from e
        path = settings.tts_model_path
        if not path or not os.path.exists(path):
            raise RuntimeError(
                f"файл модели Silero не найден: TTS_MODEL_PATH={path or '(не задан)'}"
            )
        model = None
        try:
            from torch import package

            imp = package.PackageImporter(path)
            model = imp.load_pickle("tts_models", "model")
        except Exception as e:
            log.info("PackageImporter не сработал (%s) — пробую torch.load", str(e)[:120])
            try:
                model = torch.load(path, map_location="cpu", weights_only=False)
            except TypeError:
                model = torch.load(path, map_location="cpu")  # старые версии torch
        if model is None:
            raise RuntimeError("не удалось загрузить модель Silero")
        # у нового формата (TTSModelMultiAcc_v3) метода .eval() нет
        if hasattr(model, "eval"):
            model.eval()
        speakers = getattr(model, "speakers", None)
        _model = model
        log.info("TTS-модель загружена: %s (голоса: %s)", path, speakers or "?")
        return _model


def synthesize(
    text: str,
    out_dir: str = "out/tts",
    session_id: str = "",
    settings: Settings | None = None,
) -> str | None:
    """Текст -> wav-файл (путь к нему).

    Пустой текст, отсутствие torch/модели или любая ошибка синтеза -> None (без исключения).
    """
    s = settings or get_settings()
    text = (text or "").strip()
    if not text:
        return None

    cached = _tts_cache.get(text)
    if cached and os.path.exists(cached):
        return cached  # шаблонная фраза: синтез не нужен, 0 мс

    try:
        model = _load_model(s)
    except Exception as e:
        log.warning("TTS (Silero) недоступен: %s — пробую edge-tts", e)
        return _synthesize_edge(text, s, out_dir)

    try:
        import torch

        os.makedirs(out_dir, exist_ok=True)
        prefix = session_id or uuid4().hex[:8]
        out_path = os.path.join(out_dir, f"tts_{prefix}.wav")

        try:
            audio = model.apply_tts(
                text=text, speaker=s.tts_voice, sample_rate=s.tts_sample_rate
            )
        except TypeError:
            # старые модели Silero требуют явную длительность
            audio = model.apply_tts(
                text=text,
                speaker=s.tts_voice,
                sample_rate=s.tts_sample_rate,
                duration=1.0,
            )

        pcm = (torch.clamp(audio, -1.0, 1.0).numpy() * 32767).astype("int16").reshape(-1)
        with wave.open(out_path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(s.tts_sample_rate)
            w.writeframes(pcm.tobytes())
    except Exception as e:
        log.warning("TTS: ошибка синтеза (%d симв.): %s", len(text), e)
        return None

    log.info("TTS: %d символов -> %s", len(text), out_path)
    _tts_cache[text] = out_path
    return out_path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    result = synthesize("Здравствуйте, это AI-помощник.")
    print("path:", result)