"""Автоочистка старых аудиофайлов по сроку хранения (корректировка 22.12.2026).

RETENTION_DAYS (по умолчанию 180 = «рекомендовано ≤ 6 месяцев» для 152-ФЗ;
0/отрицательное — отключено). Удаляются ТОЛЬКО аудиофайлы в DATA_DIR/uploads
и DATA_DIR/tts. Карточки лидов (leads.jsonl/leads.csv) НЕ удаляются никогда —
это деловые данные заказчика, срок их хранения определяет его регламент.
Вызывается при старте сервера (main.py, фоновый поток); исключений не бросает.
"""

from __future__ import annotations

import logging
import os
import time

from app.config import Settings, data_dir, get_settings

log = logging.getLogger(__name__)

AUDIO_SUBDIRS = ("uploads", "tts")
AUDIO_EXTENSIONS = {".wav", ".webm", ".ogg", ".oga", ".mp3", ".m4a", ".mp4", ".flac"}


def cleanup_old_audio(settings: Settings | None = None) -> int:
    """Удалить аудиофайлы старше RETENTION_DAYS. Возвращает число удалённых."""
    s = settings or get_settings()
    if s.retention_days <= 0:
        return 0
    cutoff = time.time() - s.retention_days * 86400
    removed = 0
    base = data_dir(s)
    for sub in AUDIO_SUBDIRS:
        directory = os.path.join(base, sub)
        if not os.path.isdir(directory):
            continue
        for name in os.listdir(directory):
            path = os.path.join(directory, name)
            ext = os.path.splitext(name)[1].lower()
            try:
                if not os.path.isfile(path) or ext not in AUDIO_EXTENSIONS:
                    continue
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    removed += 1
            except OSError as e:
                log.warning("retention: не удалось удалить %s: %s", path, e)
    if removed:
        log.info("retention: удалено %d старых аудиофайлов (> %d дн.) из %s",
                 removed, s.retention_days, base)
    return removed