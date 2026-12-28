"""Шаг 3 ROADMAP: уведомление о записи разговора во всех режимах.

Приветствие генерируется одной функцией greeting_text(), которую используют
engine.start() (веб-демо, live, scripted) и TelephonyBridge.start_call()
(телефония) — поэтому проверка приветствия в обоих входах = проверка всех
режимов. Памятка для клиента — LEGAL_152-FZ.md.
"""

from app.config import Settings
from app.dialog import DialogEngine, StubLLM, greeting_text
from app.telephony import TelephonyBridge

NOTICE = "разговор записывается"


def test_greeting_text_contains_notice():
    """Сама функция приветствия содержит уведомление о записи."""
    text = greeting_text("Тест-Ко")
    assert NOTICE in text.lower()
    assert "Тест-Ко" in text


def test_notice_in_all_modes(tmp_path):
    """engine.start() (web/live/scripted) и bridge.start_call() (телефония) — уведомление есть."""
    settings = Settings(company_name="Тест-Ко")

    engine = DialogEngine(settings, StubLLM())
    _session, reply = engine.start()
    assert NOTICE in reply.text.lower()

    bridge = TelephonyBridge(
        settings=settings,
        llm=StubLLM(),
        stt_fn=lambda path: "",
        tts_fn=lambda text, cid: None,
        on_card=lambda card: True,
        audio_dir=str(tmp_path / "audio"),
    )
    start = bridge.start_call()
    assert NOTICE in start["greeting"].lower()