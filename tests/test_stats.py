"""Шаг 5 ROADMAP: миниметрика /api/stats.

aggregate()/read_cards() тестируются на фейках и во временном DATA_DIR;
эндпоинт проверяется прямым вызовом с подменённым main.settings —
без TestClient-lifespan (он поднимает тяжёлый warmup STT/TTS).
"""

import json

from app import stats as stats_mod
from app.config import Settings


def _card(session, status, day="2026-12-20", missing=(), injection=False, phone=None):
    return {
        "created_at": f"{day}T10:00:00",
        "session_id": session,
        "status": status,
        "name": "Иван" if phone else None,
        "phone": phone,
        "missing": list(missing),
        "injection_attempt": injection,
    }


def test_aggregate_counts_and_rate():
    cards = [
        _card("a", "complete", phone="+79001234567"),
        _card("b", "partial", missing=("phone",)),
        _card("c", "timeout"),
        _card("d", "callback", injection=True),
        _card("e", "complete", day="2026-12-21", phone="+79001234568"),
    ]
    s = stats_mod.aggregate(cards)
    assert s["total"] == 5
    assert s["by_status"] == {"callback": 1, "complete": 2, "partial": 1, "timeout": 1}
    assert s["complete_rate_pct"] == 40.0
    assert s["injection_attempts"] == 1
    assert s["missing_slots"]["phone"] == 1
    assert [d["date"] for d in s["by_day"]] == ["2026-12-20", "2026-12-21"]
    assert s["by_day"][0]["total"] == 4
    assert s["by_day"][0]["complete"] == 1
    assert s["by_day"][1]["complete"] == 1
    # прокси «клиент не получил ответа» (корректировка 22.12.2026)
    assert s["callback_rate_pct"] == 20.0  # 1 callback из 5
    assert s["no_phone_rate_pct"] == 60.0  # 3 из 5 без телефона (b, c, d)


def test_aggregate_empty():
    s = stats_mod.aggregate([])
    assert s["total"] == 0
    assert s["complete_rate_pct"] == 0.0
    assert s["callback_rate_pct"] == 0.0
    assert s["no_phone_rate_pct"] == 0.0
    assert s["by_day"] == []
    assert s["by_status"] == {}


def test_aggregate_max_days_cap():
    cards = [_card(f"c{i}", "complete", day=f"2026-11-{i:02d}") for i in range(1, 29)]
    s = stats_mod.aggregate(cards, max_days=5)
    assert len(s["by_day"]) == 5
    assert s["by_day"][-1]["date"] == "2026-11-28"


def test_read_cards_skips_broken(tmp_path):
    (tmp_path / "leads.jsonl").write_text(
        json.dumps(_card("a", "complete")) + "\n"
        + "{битый json\n"
        + "\n"
        + json.dumps(_card("b", "timeout")) + "\n",
        encoding="utf-8",
    )
    cards = stats_mod.read_cards(Settings(data_dir=str(tmp_path)))
    assert [c["session_id"] for c in cards] == ["a", "b"]


def test_read_cards_no_file(tmp_path):
    assert stats_mod.read_cards(Settings(data_dir=str(tmp_path))) == []


def test_endpoint_and_routes(monkeypatch, tmp_path):
    """/api/stats прямым вызовом с инъекцией DATA_DIR; маршруты зарегистрированы."""
    (tmp_path / "leads.jsonl").write_text(
        json.dumps(_card("a", "complete", phone="+79001234567")) + "\n",
        encoding="utf-8",
    )
    from app import main as main_mod

    monkeypatch.setattr(
        main_mod, "settings", Settings(company_name="Тест-Ко", data_dir=str(tmp_path))
    )
    result = main_mod.stats()
    assert result["total"] == 1
    assert result["by_status"]["complete"] == 1

    routes = {r.path for r in main_mod.app.routes}
    assert "/api/stats" in routes
    assert "/stats" in routes