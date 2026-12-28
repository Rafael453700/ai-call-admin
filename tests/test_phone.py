"""Нормализация телефона (dialog.extract_phone) + полный диалог с телефоном через запятые.

Проверочные фразы из ТЗ: «8, 917, 315, 26, 26.», «917, 315, 26, 26.»,
«89001234567», «8-9-0-0-1-2-3-4-5-6-7» -> корректный +7XXXXXXXXXX.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.dialog import DialogEngine, extract_phone


def test_phone_phrases_from_spec():
    assert extract_phone("8, 917, 315, 26, 26.") == "+79173152626"
    assert extract_phone("917, 315, 26, 26.") == "+79173152626"
    assert extract_phone("89001234567") == "+79001234567"
    assert extract_phone("8-9-0-0-1-2-3-4-5-6-7") == "+79001234567"


def test_phone_with_plus_brackets_spaces():
    assert extract_phone("+7 917 315-26-26") == "+79173152626"
    assert extract_phone("мой номер (917) 315 26 26") == "+79173152626"


def test_phone_invalid_asks_again():
    assert extract_phone("1234567890") is None   # 10 цифр, первая не 9
    assert extract_phone("917 315 26 2") is None  # 9 цифр
    assert extract_phone("телефон есть") is None
    assert extract_phone("") is None


def test_full_dialog_with_comma_phone():
    engine = DialogEngine(get_settings())
    session, _ = engine.start()
    script = [
        "500 квадратных метров",
        "бетон",
        "нет",
        "Иван Петров",
        "8, 917, 315, 26, 26.",
        "да",
    ]
    reply = None
    for msg in script:
        reply = engine.handle(session, msg)
    assert session.slots["phone"] == "+79173152626"
    assert reply.done is True
    assert reply.card["status"] == "complete"
    assert reply.card["phone"] == "+79173152626"