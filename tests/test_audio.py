"""Интеграционный тест /api/audio end-to-end: faster-whisper -> dialog -> leads.

Запуск: pytest tests/ -q
Требует установленный faster-whisper и тестовые аудио в tests/fixtures/.
Фразы озвучены голосом Microsoft Irina (ru), распознавание проверено вручную.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

pytest.importorskip("faster_whisper", reason="faster-whisper не установлен")

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# Полный сценарий диалога голосом: площадь -> основание -> эксплуатируемость
# -> имя -> телефон -> подтверждение
AUDIO_SCRIPT = [
    "lead_0.wav",  # "Площадь пятьсот квадратных метров."
    "lead_1.wav",  # "Основание бетон."
    "lead_2.wav",  # "Нет, по ней не ходить."
    "lead_3.wav",  # "Меня зовут Иван Петров."
    "lead_4.wav",  # телефон 8 900 123 45 67 по цифрам
    "lead_5.wav",  # "Да, отправляйте."
]


def _session_ids_in_leads(path: Path) -> set:
    ids = set()
    if not path.exists():
        return ids
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ids.add(json.loads(line).get("session_id"))
        except json.JSONDecodeError:
            pass
    return ids


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def test_audio_full_dialog(client) -> None:
    from app.notify import _leads_paths

    leads_path = Path(_leads_paths()[0])
    leads_before = _session_ids_in_leads(leads_path)

    r = client.post("/api/session")
    assert r.status_code == 200
    sid = r.json()["session_id"]

    last = None
    for fname in AUDIO_SCRIPT:
        path = FIXTURES / fname
        assert path.exists(), f"Нет тестового аудио: {path}"
        with open(path, "rb") as f:
            r = client.post(
                "/api/audio",
                data={"session_id": sid},
                files={"file": (fname, f, "audio/wav")},
            )
        assert r.status_code == 200, r.text
        data = r.json()
        assert "error" not in data, f"Ошибка STT: {data}"
        assert data["text"].strip(), "Пустой результат распознавания"
        assert data["reply"].strip()
        last = data

    # диалог дошёл до финала, карточка complete
    assert last["done"] is True
    card = last["card"]
    assert card is not None
    assert card["session_id"] == sid
    assert card["status"] == "complete"
    assert card["area_m2"] == 500.0
    assert card["base_type"] == "concrete"
    assert card["exploitable"] is False
    assert card["name"] == "Иван Петров"
    assert card["phone"] == "+79001234567"
    assert card["missing"] == []

    # карточка сохранена в leads.jsonl
    assert sid in _session_ids_in_leads(leads_path) - leads_before