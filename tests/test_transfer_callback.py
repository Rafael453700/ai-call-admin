"""Шаг 2 ROADMAP: перевод на человека + callback-карточка.

Уровень диалога: триггеры TRANSFER_RE, приоритет над правкой в confirm,
продолжение диалога после сигнала. Уровень моста: action в результате,
end_call(status="callback") с номером caller от телефонии.
STT/TTS/CRM — инъектируемые заглушки, реальные модели не вызываются.
"""

from app.config import Settings
from app.dialog import DialogEngine, StubLLM
from app.telephony import TelephonyBridge

TRANSFER_PHRASES = [
    "соедините с оператором",
    "мне нужен человек",
    "хочу менеджера",
    "позовите специалиста",
    "переведите на специалиста",
    "дайте живого",
]

FULL_SLOTS = ["500 квадратных метров", "бетон", "нет", "Иван Петров", "+79001234567"]


def _engine() -> DialogEngine:
    return DialogEngine(Settings(company_name="Тест-Ко"), StubLLM())


def make_bridge(tmp_path, settings=None):
    """Мост с заглушками (как в test_telephony): tts -> ссылка, on_card -> копилка."""
    cards = []
    bridge = TelephonyBridge(
        settings=settings or Settings(company_name="Тест-Ко"),
        llm=StubLLM(),
        stt_fn=lambda path: "",
        tts_fn=lambda text, cid: f"fake://{cid}/{len(text)}",
        on_card=lambda card: cards.append(card) or True,
        audio_dir=str(tmp_path / "audio"),
    )
    return bridge, cards


# ---------------------------------------------------------------------------
# Уровень диалога
# ----------------------------------------------------------------


def test_transfer_triggers_action():
    """Типовые просьбы о живом человеке -> action="transfer", диалог не рвётся."""
    engine = _engine()
    session, _ = engine.start()
    for phrase in TRANSFER_PHRASES:
        reply = engine.handle(session, phrase)
        assert reply.action == "transfer", phrase
        assert reply.done is False
        assert reply.state == "greeting"  # состояние не меняется, слоты не тронуты
        assert "соединю" in reply.text.lower()


def test_transfer_priority_over_confirm_edit():
    """В confirm «нет, соедините с оператором» — перевод, а не правка поля."""
    engine = _engine()
    session, _ = engine.start()
    for line in FULL_SLOTS:
        engine.handle(session, line)
    assert session.state == "confirm"

    reply = engine.handle(session, "нет, соедините с оператором")
    assert reply.action == "transfer"
    assert reply.done is False
    assert session.state == "confirm"


def test_non_transfer_phrases():
    """Вопросы про менеджера/оператора без просьбы-глагола — не перевод."""
    engine = _engine()
    session, _ = engine.start()
    for phrase in ["кто менеджер?", "а оператор ответит?", "какая толщина мембраны нужна?"]:
        reply = engine.handle(session, phrase)
        assert reply.action is None, phrase
        assert reply.done is False


def test_dialog_continues_after_transfer():
    """Перевод — сигнал, а не смена состояния: диалог продолжается с того же шага."""
    engine = _engine()
    session, _ = engine.start()
    engine.handle(session, "500 квадратных метров")  # -> base
    r = engine.handle(session, "соедините с оператором")
    assert r.action == "transfer"
    assert r.state == "base"

    r2 = engine.handle(session, "бетон")
    assert r2.state == "exploitable"  # диалог продолжился с того же шага


# ---------------------------------------------------------------------------
# Уровень моста
# ----------------------------------------------------------------


def test_bridge_passes_action(tmp_path):
    """Мост прокидывает action="transfer" в результат реплики."""
    bridge, cards = make_bridge(tmp_path)
    cid = bridge.start_call()["call_id"]
    r = bridge.handle_utterance(cid, "мне нужен человек")
    assert r["action"] == "transfer"
    assert r["done"] is False
    assert r["card"] is None
    assert cards == []  # перевод — не карточка


def test_callback_card_with_caller(tmp_path):
    """Оператор недоступен -> end_call(status="callback"): карточка callback + caller."""
    bridge, cards = make_bridge(tmp_path)
    cid = bridge.start_call(call_id="c1", caller="+79001234567")["call_id"]
    bridge.handle_utterance(cid, "500 квадратных метров")
    bridge.handle_utterance(cid, "соедините с оператором")  # action=transfer

    end = bridge.end_call(cid, reason="no_operator", status="callback")
    assert end["delivered"] is True
    assert end["status"] == "callback"
    card = end["card"]
    assert card["status"] == "callback"
    assert card["area_m2"] == 500.0
    assert "phone" in card["missing"]
    assert card["caller"] == "+79001234567"  # телефона нет — добавлен caller от телефонии
    assert len(cards) == 1

    end2 = bridge.end_call(cid, reason="duplicate", status="callback")
    assert end2["delivered"] is False
    assert len(cards) == 1  # без дублей


def test_callback_card_keeps_phone(tmp_path):
    """Если телефон собран — карточка его сохраняет, caller не добавляется."""
    bridge, cards = make_bridge(tmp_path)
    cid = bridge.start_call(call_id="c2", caller="+79990001122")["call_id"]
    for line in FULL_SLOTS:
        bridge.handle_utterance(cid, line)
    assert bridge._calls[cid].session.state == "confirm"

    end = bridge.end_call(cid, reason="no_operator", status="callback")
    card = end["card"]
    assert card["status"] == "callback"
    assert card["phone"] == "+79001234567"
    assert "caller" not in card
    assert len(cards) == 1


def test_default_end_call_still_timeout(tmp_path):
    """Обратная совместимость: end_call без status по-прежнему доставляет timeout."""
    bridge, cards = make_bridge(tmp_path)
    cid = bridge.start_call()["call_id"]
    end = bridge.end_call(cid)
    assert end["status"] == "timeout"
    assert end["card"]["status"] == "timeout"
    assert len(cards) == 1