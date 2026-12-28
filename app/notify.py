"""Сохранение карточек лидов.

Бэкенды:
- файл (всегда): out/leads.jsonl (по одной JSON-строке) + out/leads.csv (таблица);
- Telegram (опционально): если заданы TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID;
- CRM (опционально, шаг 4 ROADMAP + корректировка 22.12.2026): Bitrix24
  (BITRIX24_WEBHOOK_URL; режимы BITRIX_API_MODE=rest3|legacy|item, по умолчанию
  rest3 — REST 3.0 /rest/api/ camelCase; при сбое fallback на legacy) и
  универсальный webhook (CRM_WEBHOOK_URL — мост к amoCRM/1С/самописной CRM,
  JSON {"source": "ai-call-admin", "card": {...}}).

send_lead() возвращает True, если карточка сохранена в файл; Telegram и CRM —
best-effort. Функция не бросает исключений: диалог завершается при любом раскладе.
"""

from __future__ import annotations

import csv
import html
import json
import logging
import os
from datetime import datetime

import requests

from app.config import Settings, data_dir, get_settings

log = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _leads_paths(settings: Settings | None = None) -> tuple[str, str]:
    out = data_dir(settings)
    return os.path.join(out, "leads.jsonl"), os.path.join(out, "leads.csv")

CSV_COLUMNS = [
    "created_at", "session_id", "status", "name", "phone",
    "area_m2", "base_type", "exploitable", "missing", "injection_attempt",
]

BASE_LABELS = {"concrete": "бетон", "profiled": "профлист", "wood": "дерево"}


def mask_phone(phone: str | None) -> str:
    """+79001234567 -> +7900***67 (для логов, полный номер не пишем)."""
    if not phone:
        return "—"
    if len(phone) > 7:
        return phone[:5] + "***" + phone[-2:]
    return "***"


def format_lead(card: dict) -> str:
    """Читаемое HTML-сообщение для Telegram; значения экранируются."""
    missing = card.get("missing") or []
    base = BASE_LABELS.get(card.get("base_type"), "—")
    exploitable = {True: "да", False: "нет"}.get(card.get("exploitable"), "—")
    area = card.get("area_m2")
    if isinstance(area, float) and area.is_integer():
        area = int(area)
    lines = [
        f"🆕 Заявка (сессия {html.escape(str(card.get('session_id', '?')))})",
        f"Площадь: {area if area is not None else '—'} м²",
        f"Основание: {html.escape(str(base))}",
        f"Эксплуатируемая: {exploitable}",
        f"Имя: {html.escape(str(card.get('name') or '—'))}",
        f"Телефон: {html.escape(str(card.get('phone') or '—'))}",
        f"Статус: {html.escape(str(card.get('status', '?')))}",
        f"Не собрано: {html.escape(', '.join(missing)) if missing else '—'}",
    ]
    if card.get("status") != "complete":
        lines.append(f"⚠️ неполная: missing={missing}")
    if card.get("injection_attempt"):
        lines.append("⚠️ возможна попытка инъекции")
    return "\n".join(lines)


def _append_jsonl(card: dict, created_at: str, path: str) -> None:
    row = {"created_at": created_at, **card}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _append_csv(card: dict, created_at: str, path: str) -> None:
    write_header = not os.path.exists(path) or os.path.getsize(path) == 0
    # utf-8-sig: BOM, чтобы Excel на Windows корректно показывал кириллицу
    with open(path, "a", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        if write_header:
            w.writerow(CSV_COLUMNS)
        w.writerow([
            created_at,
            card.get("session_id") or "",
            card.get("status") or "",
            card.get("name") or "",
            card.get("phone") or "",
            card.get("area_m2") if card.get("area_m2") is not None else "",
            card.get("base_type") or "",
            "" if card.get("exploitable") is None else str(card["exploitable"]).lower(),
            ";".join(card.get("missing") or []),
            str(bool(card.get("injection_attempt"))).lower(),
        ])


def save_lead_to_files(card: dict, settings: Settings | None = None) -> bool:
    """Файловый бэкенд (всегда включён): jsonl + csv. True — сохранено."""
    created_at = datetime.now().isoformat(timespec="seconds")
    jsonl_path, csv_path = _leads_paths(settings)
    try:
        os.makedirs(os.path.dirname(jsonl_path), exist_ok=True)
        _append_jsonl(card, created_at, jsonl_path)
        _append_csv(card, created_at, csv_path)
        return True
    except OSError as e:
        log.warning("Не удалось сохранить карточку в %s: %s", os.path.dirname(jsonl_path), e)
        return False


def send_lead(card: dict, settings: Settings | None = None) -> bool:
    """Сохранить карточку лида: файл (всегда) + Telegram (если настроен).

    True — сохранено в файл; ошибки Telegram только логируются. Исключений не бросает.
    """
    s = settings or get_settings()
    summary = {  # для лога: без полного телефона
        "session_id": card.get("session_id"),
        "status": card.get("status"),
        "missing": card.get("missing"),
        "injection_attempt": card.get("injection_attempt"),
        "phone": mask_phone(card.get("phone")),
    }
    summary_json = json.dumps(summary, ensure_ascii=False)

    file_ok = save_lead_to_files(card, s)
    if file_ok:
        log.info("Карточка сохранена в файл: %s", summary_json)
    else:
        log.warning("Карточка НЕ сохранена в файл: %s", summary_json)

    if s.telegram_bot_token and s.telegram_chat_id:
        try:
            url = f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage"
            r = requests.post(
                url,
                json={
                    "chat_id": s.telegram_chat_id,
                    "text": format_lead(card),
                    "parse_mode": "HTML",
                },
                timeout=s.telegram_timeout_sec,
            )
            r.raise_for_status()
            log.info("Карточка отправлена в Telegram: %s", summary_json)
        except Exception as e:
            log.warning("Ошибка отправки в Telegram: %s", e)

    if s.bitrix24_webhook_url or s.crm_webhook_url:
        send_to_crm(card, s)  # best-effort: ошибки логируются внутри

    return file_ok


def _lead_fields_legacy(card: dict) -> dict:
    """Поля лида в старом формате (/rest/, FIELDS капсом) — режим legacy."""
    base = BASE_LABELS.get(card.get("base_type"), "—")
    area = card.get("area_m2")
    if isinstance(area, float) and area.is_integer():
        area = int(area)
    area_part = f"{area} м²" if area is not None else "площадь не указана"
    fields: dict = {
        "TITLE": f"Заявка со звонка ({card.get('status', '?')}): {area_part}, {base}",
        "NAME": card.get("name") or "Без имени",
        "SOURCE_ID": "WEB",
    }
    if card.get("phone"):
        fields["PHONE"] = [{"VALUE": card["phone"], "VALUE_TYPE": "WORK"}]
    return fields


def _lead_fields_camel(card: dict) -> dict:
    """Поля лида в camelCase (REST 3.0 /rest/api/ и универсальный crm.item.add).

    Телефон — мультиполе fm [{typeId: PHONE, valueType: WORK, value}] — формат
    по докам универсальных методов (apidocs.bitrix24.com, получено 22.12.2026);
    на портале клиента сверить при первом внедрении. sourceId не передаём:
    невалидное значение источника может уронить создание, дефолт безопаснее.
    """
    base = BASE_LABELS.get(card.get("base_type"), "—")
    area = card.get("area_m2")
    if isinstance(area, float) and area.is_integer():
        area = int(area)
    area_part = f"{area} м²" if area is not None else "площадь не указана"
    fields: dict = {
        "title": f"Заявка со звонка ({card.get('status', '?')}): {area_part}, {base}",
        "name": card.get("name") or "Без имени",
        "sourceDescription": (
            f"AI-администратор звонков, сессия {card.get('session_id', '?')}, "
            f"статус {card.get('status', '?')}"
        ),
    }
    if card.get("phone"):
        fields["fm"] = [{"typeId": "PHONE", "valueType": "WORK", "value": card["phone"]}]
    return fields


_BITRIX_MODES = ("rest3", "legacy", "item")


def _bitrix24_payload(card: dict, mode: str) -> dict:
    if mode == "legacy":
        return {"fields": _lead_fields_legacy(card)}
    if mode == "item":
        # entityTypeId лида = 1 (apidocs.bitrix24.com, crm.item.add)
        return {"entityTypeId": 1, "fields": _lead_fields_camel(card)}
    return {"fields": _lead_fields_camel(card)}  # rest3


def _bitrix24_url(webhook_url: str, mode: str) -> str:
    base = webhook_url.rstrip("/")
    if mode == "rest3" and "/rest/" in base:
        # REST 3.0: тот же вебхук, но адрес /rest/api/ вместо /rest/
        base = base.replace("/rest/", "/rest/api/", 1)
    method = "crm.item.add" if mode == "item" else "crm.lead.add"
    return f"{base}/{method}.json"


def _bitrix24_call(card: dict, s: Settings, mode: str) -> tuple[bool, str]:
    """Один POST в Bitrix24. Успех — HTTP ok и result != None в ответе.

    legacy отдаёт result=id (число), REST 3.0/item — result={"id": ...};
    проверка «есть result» покрывает оба формата.
    """
    url = _bitrix24_url(s.bitrix24_webhook_url, mode)
    try:
        r = requests.post(url, json=_bitrix24_payload(card, mode), timeout=s.crm_timeout_sec)
        data = r.json() if r.content else {}
        result = data.get("result") if isinstance(data, dict) else None
        if r.ok and isinstance(data, dict) and result is not None:
            log.info("Bitrix24 (%s): карточка доставлена session=%s result=%s",
                     mode, card.get("session_id"), str(result)[:80])
            return True, ""
        if isinstance(data, dict):
            err = data.get("error_description") or data.get("error") or f"HTTP {r.status_code}"
        else:
            err = f"HTTP {r.status_code}"
        return False, err
    except Exception as e:
        return False, str(e)


def _bitrix24_send(card: dict, s: Settings) -> bool:
    """Доставка в Bitrix24 с выбором режима и fallback.

    rest3 (по умолчанию) — REST 3.0: crm.lead.add по адресу /rest/api/ с
    camelCase-полями; рекомендован вендором (apidocs.bitrix24.com, получено
    22.12.2026). legacy — старый crm.lead.add (/rest/, FIELDS). item —
    универсальный crm.item.add, в доках помечен DEPRECATED (разработка
    прекращена), оставлен как опция. При сбое rest3/item — автоматический
    fallback на legacy. Исключений не бросает.
    """
    mode = s.bitrix_api_mode if s.bitrix_api_mode in _BITRIX_MODES else "rest3"
    if mode != s.bitrix_api_mode:
        log.warning("Bitrix24: неизвестный BITRIX_API_MODE=%r — использую rest3", s.bitrix_api_mode)
    chain = ("legacy",) if mode == "legacy" else (mode, "legacy")
    last_err = ""
    for m in chain:
        ok, err = _bitrix24_call(card, s, m)
        if ok:
            return True
        last_err = err
        if m != chain[-1]:
            log.warning("Bitrix24: %s не сработал (%s) — fallback на %s", m, err, chain[-1])
    log.warning("Bitrix24: карточка НЕ доставлена session=%s: %s", card.get("session_id"), last_err)
    return False


def _crm_webhook_send(card: dict, s: Settings) -> bool:
    """POST карточки на универсальный webhook клиента. Успех — любой 2xx."""
    try:
        r = requests.post(
            s.crm_webhook_url,
            json={"source": "ai-call-admin", "card": card},
            timeout=s.crm_timeout_sec,
        )
        if r.ok:
            log.info("CRM webhook: карточка доставлена session=%s HTTP %d",
                     card.get("session_id"), r.status_code)
            return True
        log.warning("CRM webhook: HTTP %d session=%s", r.status_code, card.get("session_id"))
    except Exception as e:
        log.warning("CRM webhook: ошибка отправки карточки session=%s: %s", card.get("session_id"), e)
    return False


def send_to_crm(card: dict, settings: Settings | None = None) -> bool:
    """Доставить карточку в настроенные CRM-бэкенды (Bitrix24 + универсальный webhook).

    Каждый бэкенд — best-effort: ошибки логируются, исключения не бросаются.
    True — хотя бы один из настроенных бэкендов принял карточку; False — не
    настроено ничего или никто не принял. На возврат send_lead() не влияет
    (надёжный бэкенд — файл).
    """
    s = settings or get_settings()
    delivered = False
    if s.bitrix24_webhook_url:
        delivered = _bitrix24_send(card, s) or delivered
    if s.crm_webhook_url:
        delivered = _crm_webhook_send(card, s) or delivered
    return delivered


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    fake_card = {
        "session_id": "8f3a1c2d",
        "status": "complete",
        "name": "Иван",
        "phone": "+79001234567",
        "area_m2": 120.0,
        "base_type": "concrete",
        "exploitable": False,
        "missing": [],
        "injection_attempt": False,
    }
    print("format:")
    print(format_lead(fake_card))
    print("saved:", send_lead(fake_card))
    jsonl_path, csv_path = _leads_paths()
    print("jsonl:", jsonl_path)
    print("csv:", csv_path)