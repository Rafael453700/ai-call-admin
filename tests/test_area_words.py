"""Площадь русскими числительными + новая логика пропусков (вместо обрыва диалога).

ТЗ-кейсы:
- «Тысяча квадратных метров» -> area_m2=1000;
- два промаха по площади -> слот в missing, диалог продолжается, финал partial
  с заполненным телефоном;
- полный диалог с «Тысяча квадратных метров» -> complete.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.dialog import DialogEngine, extract_area  # noqa: E402


def _engine() -> DialogEngine:
    return DialogEngine(Settings(max_retries_per_slot=2))


def _run(messages: list[str]):
    engine = _engine()
    session, reply = engine.start()
    for msg in messages:
        reply = engine.handle(session, msg)
    return session, reply


def test_extract_area_words():
    assert extract_area("Тысяча квадратных метров") == 1000.0
    assert extract_area("Две тысячи") == 2000.0
    assert extract_area("Пятьсот метров") == 500.0
    assert extract_area("Сто двадцать") == 120.0
    assert extract_area("Полторы тысячи квадратных метров") == 1500.0
    assert extract_area("тысяча пятьсот") == 1500.0
    assert extract_area("120 м2") == 120.0  # цифры по-прежнему работают
    assert extract_area("не знаю") is None
    assert extract_area("") is None


def test_two_area_misses_then_partial_with_phone():
    """Два промаха по площади -> основание/имя/телефон собираются -> partial, missing=["area_m2"]."""
    session, reply = _run([
        "не знаю",            # промах 1 -> переспрос
        "не понял",           # промах 2 -> площадь пропущена, вопрос основания
        "бетон",
        "нет",
        "Иван Петров",
        "8, 917, 315, 26, 26.",
    ])
    assert reply.done is True
    assert reply.card["status"] == "partial"
    assert reply.card["phone"] == "+79173152626"
    assert reply.card["missing"] == ["area_m2"]
    assert session.slots["base_type"] == "concrete"
    assert session.slots["name"] == "Иван Петров"
    assert session.slots["exploitable"] is False


def test_full_dialog_with_words_to_complete():
    session, reply = _run([
        "Тысяча квадратных метров",
        "бетон",
        "нет, по ней не ходить",
        "Иван Петров",
        "8, 917, 315, 26, 26.",
        "да",
    ])
    assert reply.done is True
    assert reply.card["status"] == "complete"
    assert reply.card["area_m2"] == 1000.0
    assert reply.card["phone"] == "+79173152626"
    assert reply.card["missing"] == []


def test_name_skipped_after_all_steps_partial():
    """Имя не собрано (2 промаха) -> остальные шаги спрашиваются -> partial с missing=["name"]."""
    session, reply = _run([
        "500 м2",
        "бетон",
        "нет",
        "???",  # промах имени 1
        "???",  # промах имени 2 -> имя пропущено, спрашиваем телефон
        "89001234567",
    ])
    assert reply.done is True
    assert reply.card["status"] == "partial"
    assert reply.card["missing"] == ["name"]
    assert reply.card["phone"] == "+79001234567"


def test_phone_never_skipped_partial_when_missing():
    """Телефон не собран (2 промаха) -> partial, диалог не продолжается вечно."""
    session, reply = _run([
        "500 м2",
        "бетон",
        "нет",
        "Иван",
        "не знаю",
        "не понял",
    ])
    assert reply.done is True
    assert reply.card["status"] == "partial"
    assert reply.card["phone"] is None
    assert "phone" in reply.card["missing"]


def test_stop_word_finishes_dialog():
    """«Хватит» — пользователь сам завершил: partial, диалог не продолжается."""
    session, reply = _run(["500 м2", "хватит"])
    assert reply.done is True
    assert reply.card["status"] == "partial"