"""Настройки MVP из .env (stdlib + python-dotenv, если установлен)."""

from __future__ import annotations

import os
from dataclasses import dataclass

try:  # python-dotenv опционален: без него читаем только реальное окружение
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name) or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # Компания (подставляется в приветствие)
    company_name: str = _env("COMPANY_NAME", "Кровля-Опт")

    # Демо-режим: live — реальные STT/TTS; scripted — /api/audio идёт по сценарию
    # (запись демо-видео: без Whisper, ответы из TTS-кэша, ~0 задержки)
    demo_mode: str = _env("DEMO_MODE", "live").lower()

    # LLM: auto | ollama | gigachat | stub
    llm_provider: str = _env("LLM_PROVIDER", "stub").lower()
    ollama_base_url: str = _env("OLLAMA_BASE_URL", "http://localhost:11434")
    ollama_model: str = _env("OLLAMA_MODEL", "qwen2.5:7b")
    gigachat_base_url: str = _env("GIGACHAT_BASE_URL", "https://gigachat.devices.sberbank.ru")
    gigachat_client_id: str = _env("GIGACHAT_CLIENT_ID")
    gigachat_client_secret: str = _env("GIGACHAT_CLIENT_SECRET")
    gigachat_api_key: str = _env("GIGACHAT_API_KEY")  # готовый ключ вместо OAuth
    gigachat_model: str = _env("GIGACHAT_MODEL", "GigaChat")
    llm_timeout_sec: float = _env_float("LLM_TIMEOUT_SEC", 20.0)

    # Лимиты диалога
    max_turns: int = _env_int("MAX_TURNS", 14)            # жёсткий потолок реплик клиента
    max_retries_per_slot: int = _env_int("MAX_SLOT_RETRIES", 2)  # попыток на слот; далее слот пропускается в missing (диалог продолжается)
    session_ttl_sec: int = _env_int("SESSION_TTL_SEC", 900)

    # Telegram (на этапе каркаса не используется, но настройки уже заданы)
    telegram_bot_token: str = _env("TELEGRAM_BOT_TOKEN")
    telegram_chat_id: str = _env("TELEGRAM_CHAT_ID")
    telegram_timeout_sec: float = _env_float("TELEGRAM_TIMEOUT_SEC", 10.0)

    # CRM (шаг 4 ROADMAP): Bitrix24 (бесплатный тариф, входящий webhook) +
    # универсальный webhook на любую систему клиента (мост к amoCRM/1С/самописной).
    # Ключи только через .env; пустые значения -> бэкенд выключен.
    bitrix24_webhook_url: str = _env("BITRIX24_WEBHOOK_URL")
    crm_webhook_url: str = _env("CRM_WEBHOOK_URL")
    crm_timeout_sec: float = _env_float("CRM_TIMEOUT_SEC", 10.0)
    # Режим API Bitrix24 (офиц. доки apidocs.bitrix24.com, получены 22.12.2026):
    # rest3 — REST 3.0 crm.lead.add (/rest/api/, camelCase) — рекомендован вендором;
    # legacy — старый crm.lead.add (/rest/, FIELDS); item — универсальный
    # crm.item.add (в доках помечен DEPRECATED: разработка прекращена).
    # В режимах rest3/item при сбое — автоматический fallback на legacy.
    bitrix_api_mode: str = _env("BITRIX_API_MODE", "rest3").lower()

    # Куда писать карточки лидов и загруженное аудио (в Docker — /data)
    data_dir: str = _env("DATA_DIR", "")  # пусто -> <проект>/out
    # Срок хранения аудио (152-ФЗ: рекомендовано ≤ 6 месяцев): старые файлы в
    # DATA_DIR/uploads и DATA_DIR/tts удаляются при старте сервера (app/cleanup.py);
    # 0/отрицательное — отключено. leads.jsonl/leads.csv НЕ удаляются никогда.
    retention_days: int = _env_int("RETENTION_DAYS", 180)

    # STT (faster-whisper, локально): large-v3-turbo — лучшее качество на CPU;
    # при нехватке ресурсов — medium/small/base
    whisper_model: str = _env("WHISPER_MODEL", "large-v3-turbo")
    whisper_language: str = _env("WHISPER_LANGUAGE", "ru")
    tts_model_path: str = _env(
        "TTS_MODEL_PATH",
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "models", "v3_7ru.pt",
        ),
    )  # путь к .pt-модели Silero; по умолчанию <проект>/models/v3_7ru.pt
    tts_voice: str = _env("TTS_VOICE", "aidar")  # голос Silero: aidar|baya|eugene|kseniya|xenia
    tts_sample_rate: int = _env_int("TTS_SAMPLE_RATE", 48000)


def get_settings() -> Settings:
    return Settings()


def data_dir(settings: Settings | None = None) -> str:
    """Каталог данных: DATA_DIR из настроек, иначе <проект>/out."""
    s = settings or get_settings()
    if s.data_dir:
        return s.data_dir
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(project_root, "out")