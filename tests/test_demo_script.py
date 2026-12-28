"""Сценарный режим DEMO_MODE=scripted: целостность сценария (без TTS и без сети)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import demo_script  # noqa: E402
from app.config import Settings  # noqa: E402
from app.dialog import DialogEngine  # noqa: E402


def test_scenario_completes_dialog():
    """Все шаги CLIENT_STEPS по порядку доводят диалог до complete."""
    engine = DialogEngine(Settings())
    session, _ = engine.start()
    for expected in demo_script.CLIENT_STEPS:
        step_no, text = demo_script.next_step_text(session.state)
        assert text == expected, f"состояние {session.state}: ожидался шаг {step_no}"
        reply = engine.handle(session, text)
    assert reply.done is True
    assert reply.card["status"] == "complete"
    assert reply.card["area_m2"] == 500.0
    assert reply.card["base_type"] == "concrete"
    assert reply.card["exploitable"] is False
    assert reply.card["name"] == "Иван Петров"
    assert reply.card["phone"] == "+79001234567"
    assert reply.card["missing"] == []


def test_step_mapping_covers_states():
    """Все рабочие состояния отображаются в шаги, нумерация 1-based, без выхода за диапазон."""
    for state in ("greeting", "area", "base", "exploitable", "name", "phone", "confirm"):
        step_no, text = demo_script.next_step_text(state)
        assert 1 <= step_no <= len(demo_script.CLIENT_STEPS)
        assert text == demo_script.CLIENT_STEPS[step_no - 1]
    # неизвестное состояние (done) — первый шаг, без IndexError
    assert demo_script.next_step_text("done")[0] == 1


def test_expected_replies_include_dynamic_confirm():
    """expected_replies — все реплики бота сценария, включая динамическое «Итого: …»."""
    from app import dialog

    replies = demo_script.expected_replies(Settings())
    assert any("Итого" in r for r in replies)
    # статические фразы уже кэшируются со старта (STATIC_PHRASES), динамическая синтезируется дополнительно
    for r in replies:
        assert r in dialog.STATIC_PHRASES or "Итого" in r