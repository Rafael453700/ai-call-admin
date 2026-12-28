"""Шаг 4 ROADMAP + корректировка 22.12.2026: Bitrix24 (режимы rest3/legacy/item,
fallback на legacy) + универсальный webhook.

Статусы методов сверены по официальным докам apidocs.bitrix24.com (получены
22.12.2026): REST 3.0 crm.lead.add (/rest/api/, camelCase, result={"id":...}) —
рекомендован; crm.item.add помечен DEPRECATED (разработка прекращена;
entityTypeId лида = 1); legacy crm.lead.add (/rest/, FIELDS, result=id) — работает.
requests.post подменяется фейком — сети нет.
"""

import requests
import pytest

from app import notify
from app.config import Settings

CARD = {
    "session_id": "abc123",
    "status": "complete",
    "name": "Иван Петров",
    "phone": "+79001234567",
    "area_m2": 500.0,
    "base_type": "concrete",
    "exploitable": False,
    "missing": [],
    "injection_attempt": False,
}

B24 = "https://b24.test/rest/1/abc/"


class FakeResponse:
    def __init__(self, ok=True, status_code=200, payload=None, content=b"{}"):
        self.ok = ok
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.content = content

    def json(self):
        return self._payload


@pytest.fixture
def recorder(monkeypatch):
    """Перехват requests.post: список вызовов + ответ/исключение/очередь ответов."""
    calls = []
    state = {"response": FakeResponse(payload={"result": 42}), "exc": None, "responses": []}

    def fake_post(url, json=None, timeout=None, **kwargs):
        calls.append({"url": url, "json": json, "timeout": timeout})
        if state["exc"]:
            raise state["exc"]
        if state["responses"]:
            return state["responses"].pop(0)
        return state["response"]

    monkeypatch.setattr(requests, "post", fake_post)
    return calls, state


# --- payload по форматам ---


def test_legacy_fields():
    f = notify._lead_fields_legacy(CARD)
    assert "500" in f["TITLE"]
    assert "бетон" in f["TITLE"]
    assert f["NAME"] == "Иван Петров"
    assert f["PHONE"] == [{"VALUE": "+79001234567", "VALUE_TYPE": "WORK"}]
    assert "PHONE" not in notify._lead_fields_legacy({**CARD, "phone": None})


def test_camel_fields():
    f = notify._lead_fields_camel(CARD)
    assert "500" in f["title"]
    assert "бетон" in f["title"]
    assert f["name"] == "Иван Петров"
    assert f["fm"] == [{"typeId": "PHONE", "valueType": "WORK", "value": "+79001234567"}]
    assert "TITLE" not in f  # camelCase, без капса
    assert "fm" not in notify._lead_fields_camel({**CARD, "phone": None})


def test_item_payload_entity_type():
    p = notify._bitrix24_payload(CARD, "item")
    assert p["entityTypeId"] == 1  # лид по apidocs.bitrix24.com
    assert "title" in p["fields"]


# --- режимы: URL и payload ---


def test_rest3_default_url(recorder):
    calls, _ = recorder
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24)  # по умолчанию rest3
    assert s.bitrix_api_mode == "rest3"
    assert notify.send_to_crm(CARD, s) is True
    assert len(calls) == 1
    assert calls[0]["url"] == "https://b24.test/rest/api/1/abc/crm.lead.add.json"
    assert "title" in calls[0]["json"]["fields"]
    assert calls[0]["timeout"] == 10.0


def test_legacy_mode_url(recorder):
    calls, _ = recorder
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24, bitrix_api_mode="legacy")
    assert notify.send_to_crm(CARD, s) is True
    assert len(calls) == 1
    assert calls[0]["url"] == "https://b24.test/rest/1/abc/crm.lead.add.json"
    assert "TITLE" in calls[0]["json"]["fields"]


def test_item_mode_url(recorder):
    calls, _ = recorder
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24, bitrix_api_mode="item")
    assert notify.send_to_crm(CARD, s) is True
    assert len(calls) == 1
    assert calls[0]["url"] == "https://b24.test/rest/1/abc/crm.item.add.json"
    assert calls[0]["json"]["entityTypeId"] == 1


def test_unknown_mode_falls_back_to_rest3(recorder):
    calls, _ = recorder
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24, bitrix_api_mode="magic")
    assert notify.send_to_crm(CARD, s) is True
    assert calls[0]["url"].endswith("/rest/api/1/abc/crm.lead.add.json")


# --- fallback ---


def test_rest3_fallback_to_legacy(recorder):
    calls, state = recorder
    state["responses"] = [
        FakeResponse(ok=False, status_code=500, payload={}),
        FakeResponse(payload={"result": 77}),
    ]
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24)
    assert notify.send_to_crm(CARD, s) is True
    assert [c["url"] for c in calls] == [
        "https://b24.test/rest/api/1/abc/crm.lead.add.json",
        "https://b24.test/rest/1/abc/crm.lead.add.json",
    ]


def test_item_fallback_to_legacy(recorder):
    calls, state = recorder
    state["responses"] = [
        FakeResponse(payload={"error": "ENTITY_TYPE_NOT_SUPPORTED"}),
        FakeResponse(payload={"result": 5}),
    ]
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24, bitrix_api_mode="item")
    assert notify.send_to_crm(CARD, s) is True
    assert len(calls) == 2
    assert calls[1]["url"].endswith("/crm.lead.add.json")


def test_api_error_inside_200_falls_back_and_fails(recorder):
    """HTTP 200 с error и без result — неудача; fallback тоже падает."""
    calls, state = recorder
    state["response"] = FakeResponse(payload={"error": "INSUFFICIENT_CRED",
                                              "error_description": "Нет прав CRM"})
    s = Settings(company_name="Тест-Ко", bitrix24_webhook_url=B24)
    assert notify.send_to_crm(CARD, s) is False
    assert len(calls) == 2  # rest3 + legacy


# --- универсальный webhook ---


def test_universal_webhook(recorder):
    calls, _ = recorder
    s = Settings(company_name="Тест-Ко", crm_webhook_url="https://crm.test/hook")
    assert notify.send_to_crm(CARD, s) is True
    assert len(calls) == 1
    assert calls[0]["url"] == "https://crm.test/hook"
    body = calls[0]["json"]
    assert body["source"] == "ai-call-admin"
    assert body["card"]["session_id"] == "abc123"


def test_both_backends(recorder):
    """Bitrix24 (rest3+legacy=2 попытки) + webhook: оба падают -> False; успех -> True."""
    calls, state = recorder
    s = Settings(company_name="Тест-Ко",
                 bitrix24_webhook_url=B24,
                 crm_webhook_url="https://crm.test/hook")

    state["response"] = FakeResponse(ok=False, status_code=500, payload={})
    assert notify.send_to_crm(CARD, s) is False
    assert len(calls) == 3

    state["response"] = FakeResponse(payload={"result": {"id": 7}})
    assert notify.send_to_crm(CARD, s) is True
    assert len(calls) == 5  # rest3 с первого раза, без fallback


def test_not_configured_no_requests(recorder):
    calls, _ = recorder
    s = Settings(company_name="Тест-Ко")
    assert notify.send_to_crm(CARD, s) is False
    assert calls == []


def test_send_lead_survives_crm_failure(recorder, tmp_path):
    """CRM недоступна -> send_lead сохраняет файл и возвращает True, без исключений."""
    _, state = recorder
    state["exc"] = RuntimeError("сеть упала")
    s = Settings(company_name="Тест-Ко", data_dir=str(tmp_path),
                 bitrix24_webhook_url=B24)
    assert notify.send_lead(CARD, s) is True
    assert (tmp_path / "leads.jsonl").exists()
    assert (tmp_path / "leads.csv").exists()