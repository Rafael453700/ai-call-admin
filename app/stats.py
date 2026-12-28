"""Миниметрика обработки входящих звонков из карточек лидов (leads.jsonl).

Шаг 5 ROADMAP: формула покупки-2026 «процесс + измеримый результат».
Метрики рынка: закрыто без человека (% complete), пропущено, разрезы по дням.

aggregate() — чистая функция по списку карточек, тестируется без диска.
Пропущенные звонки (без ответа) сюда пока не входят: появятся после шага 7,
когда телефонный мост начнёт получать журнал вызовов АТС.
"""

from __future__ import annotations

import json
import logging
import os

from app.config import Settings
from app.notify import _leads_paths

log = logging.getLogger(__name__)

STATUSES = ("complete", "partial", "timeout", "callback")


def read_cards(settings: Settings | None = None) -> list[dict]:
    """Все карточки из leads.jsonl (битые строки пропускаются с WARNING)."""
    leads_jsonl, _ = _leads_paths(settings)
    if not os.path.exists(leads_jsonl):
        return []
    cards: list[dict] = []
    with open(leads_jsonl, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                cards.append(json.loads(line))
            except json.JSONDecodeError:
                log.warning("Битая строка в %s, пропущена", leads_jsonl)
    return cards


def aggregate(cards: list[dict], max_days: int = 90) -> dict:
    """Сводка: всего, по статусам, доля закрытых, инъекции, пропущенные слоты, по дням."""
    by_status: dict[str, int] = {}
    injections = 0
    missing_slots: dict[str, int] = {}
    days: dict[str, dict] = {}

    for card in cards:
        status = str(card.get("status") or "?")
        by_status[status] = by_status.get(status, 0) + 1
        if card.get("injection_attempt"):
            injections += 1
        for slot in card.get("missing") or []:
            missing_slots[slot] = missing_slots.get(slot, 0) + 1
        day = str(card.get("created_at") or "")[:10]
        if day:
            entry = days.setdefault(day, {"date": day, "total": 0})
            entry["total"] += 1
            entry[status] = entry.get(status, 0) + 1

    total = len(cards)
    complete = by_status.get("complete", 0)
    callback = by_status.get("callback", 0)
    # Прокси «клиент не получил ответа» (корректировка 22.12.2026): настоящие
    # пропущенные звонки появятся на шаге 7 (журнал АТС), а карточка без
    # телефона = диалог не дошёл до подтверждения/callback.
    no_phone = sum(1 for c in cards if c.get("phone") is None)
    return {
        "total": total,
        "by_status": dict(sorted(by_status.items())),
        "complete_rate_pct": round(complete / total * 100, 1) if total else 0.0,
        "callback_rate_pct": round(callback / total * 100, 1) if total else 0.0,
        "no_phone_rate_pct": round(no_phone / total * 100, 1) if total else 0.0,
        "injection_attempts": injections,
        "missing_slots": dict(sorted(missing_slots.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_day": sorted(days.values(), key=lambda d: d["date"])[-max_days:],
    }