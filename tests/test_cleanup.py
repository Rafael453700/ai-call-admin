"""Корректировка 22.12.2026: RETENTION_DAYS — автоочистка старых аудиофайлов.

Удаляются только аудио в DATA_DIR/uploads и DATA_DIR/tts; leads.jsonl/leads.csv
и файлы не-аудио не трогаются никогда (деловые данные заказчика).
"""

import os
import time

from app import cleanup
from app.config import Settings

OLD = time.time() - 200 * 86400  # 200 дней назад
NEW = time.time() - 1 * 86400    # вчера


def _touch(path, mtime):
    path.write_bytes(b"x")
    os.utime(path, (mtime, mtime))
    return path


def test_old_audio_removed_leads_untouched(tmp_path):
    up = tmp_path / "uploads"
    up.mkdir()
    (tmp_path / "tts").mkdir()
    old_wav = _touch(up / "old.wav", OLD)
    new_wav = _touch(up / "new.wav", NEW)
    old_mp3 = _touch(tmp_path / "tts" / "old.mp3", OLD)
    _touch(tmp_path / "leads.jsonl", OLD)
    _touch(tmp_path / "leads.csv", OLD)
    _touch(up / "notes.txt", OLD)  # не аудио — не удаляем

    s = Settings(company_name="Тест-Ко", data_dir=str(tmp_path), retention_days=180)
    removed = cleanup.cleanup_old_audio(s)

    assert removed == 2
    assert not old_wav.exists()
    assert not old_mp3.exists()
    assert new_wav.exists()
    assert (tmp_path / "leads.jsonl").exists()
    assert (tmp_path / "leads.csv").exists()
    assert (up / "notes.txt").exists()


def test_retention_disabled(tmp_path):
    up = tmp_path / "uploads"
    up.mkdir()
    old_wav = _touch(up / "old.wav", OLD)
    s = Settings(company_name="Тест-Ко", data_dir=str(tmp_path), retention_days=0)
    assert cleanup.cleanup_old_audio(s) == 0
    assert old_wav.exists()


def test_missing_dirs_ok(tmp_path):
    s = Settings(company_name="Тест-Ко", data_dir=str(tmp_path), retention_days=180)
    assert cleanup.cleanup_old_audio(s) == 0