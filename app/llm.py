"""Единый интерфейс LLM: Stub / Ollama / GigaChat, выбор через LLM_PROVIDER."""

from __future__ import annotations

import base64
import json
import logging
import time
import uuid

import requests

from app.config import Settings, get_settings

log = logging.getLogger(__name__)


class LLMError(Exception):
    """Сетевая/таймаут/иная ошибка LLM — dialog ловит её и продолжает сценарий."""


# Подсказки для fallback-извлечения слотов (используется dialog.DialogEngine)
SLOT_HINTS = {
    "area_m2": "площадь кровли в квадратных метрах (число)",
    "base_type": "тип основания: одно из concrete, profiled, wood",
    "exploitable": "эксплуатируемая ли кровля, по ней можно ходить: true или false",
    "name": "имя человека (строка)",
    "phone": "номер телефона (строка)",
}


def _parse_slot_json(raw: str, slot: str):
    """Достать значение слота из JSON-ответа модели; при мусоре — None."""
    if not raw:
        return None
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return data.get(slot, data.get("value"))


# ---------------------------------------------------------------------------
# Адаптеры
# ---------------------------------------------------------------------------


class BaseLLM:
    name: str = "base"

    def chat(self, system: str, user: str, timeout: int = 120) -> str:
        raise NotImplementedError

    def extract(self, text: str, slot: str) -> dict:
        """Fallback-извлечение слота через chat: {slot: value} или {}.

        Никогда не бросает — при ошибке пустой словарь, диалог продолжится
        переспросом (основное извлечение в dialog.py делает regex).
        """
        try:
            raw = self.chat(
                "Ты извлекаешь данные из реплик клиента. Отвечай только валидным JSON-объектом, без пояснений.",
                f"Извлеки поле '{slot}' ({SLOT_HINTS.get(slot, 'значение')}) из реплики. "
                f"Если значение не названо — null. Реплика: {text!r}",
            )
            value = _parse_slot_json(raw, slot)
            return {slot: value} if value is not None else {}
        except Exception as e:
            log.warning("LLM extract не сработал (слот %s): %s", slot, e)
            return {}


class StubLLM(BaseLLM):
    """Заглушка без сети: короткие шаблонные ответы (тесты, fallback)."""

    name = "stub"

    def chat(self, system: str, user: str, timeout: int = 120) -> str:
        return "Понял вас. Давайте продолжим — я задам вопрос ещё раз."


class OllamaLLM(BaseLLM):
    """Локальный Ollama: POST /api/chat, stream=false. Таймаут по умолчанию 120 с."""

    name = "ollama"

    def __init__(self, base_url: str, model: str, timeout: int = 120) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def chat(self, system: str, user: str, timeout: int | None = None) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
        }
        try:
            r = requests.post(
                f"{self.base_url}/api/chat", json=payload, timeout=timeout or self.timeout
            )
            r.raise_for_status()
            text = r.json()["message"]["content"].strip()
        except requests.exceptions.Timeout as e:
            raise LLMError(f"Ollama: таймаут запроса ({self.model}): {e}") from e
        except requests.exceptions.ConnectionError as e:
            raise LLMError(f"Ollama: сервер недоступен ({self.base_url}): {e}") from e
        except (requests.RequestException, KeyError, ValueError) as e:
            raise LLMError(f"Ollama: ошибка запроса: {e}") from e
        log.info("LLM(ollama/%s) ok, %d символов", self.model, len(text))
        return text


class GigaChatLLM(BaseLLM):
    """GigaChat: OAuth с кэшированием токена в памяти + /api/v1/chat/completions."""

    name = "gigachat"

    def __init__(
        self,
        base_url: str,
        client_id: str,
        client_secret: str,
        api_key: str = "",
        model: str = "GigaChat",
        timeout: int = 60,
    ) -> None:
        if not (client_id and client_secret) and not api_key:
            raise LLMError("GigaChat: нет credentials (GIGACHAT_CLIENT_ID/SECRET или GIGACHAT_API_KEY)")
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self.client_secret = client_secret
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._token: str = ""
        self._token_exp: float = 0.0  # unix-время истечения

    def _get_token(self) -> str:
        if self.api_key:
            return self.api_key
        if self._token and time.time() < self._token_exp - 60:
            return self._token  # токен ещё действителен — не запрашиваем заново
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        headers = {
            "Authorization": f"Basic {basic}",
            "RqUID": str(uuid.uuid4()),
            "Content-Type": "application/json",
        }
        try:
            r = requests.post(
                f"{self.base_url}/api/v2/oauth",
                headers=headers,
                json={"scope": "GIGACHAT_API_PERS"},
                timeout=self.timeout,
                verify=False,  # GigaChat: Russian CA, без verify запрос падает
            )
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise LLMError(f"GigaChat: ошибка OAuth: {e}") from e
        self._token = data["access_token"]
        self._token_exp = time.time() + 25 * 60  # токен живёт ~30 мин, берём с запасом
        log.info("GigaChat: получен новый токен")
        return self._token

    def chat(self, system: str, user: str, timeout: int | None = None) -> str:
        headers = {
            "Authorization": f"Bearer {self._get_token()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
        }
        try:
            r = requests.post(
                f"{self.base_url}/api/v1/chat/completions",
                json=payload,
                headers=headers,
                timeout=timeout or self.timeout,
                verify=False,
            )
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"].strip()
        except (requests.RequestException, KeyError, ValueError, IndexError) as e:
            raise LLMError(f"GigaChat: ошибка запроса: {e}") from e
        log.info("LLM(gigachat/%s) ok, %d символов", self.model, len(text))
        return text


# ---------------------------------------------------------------------------
# Фабрика
# ---------------------------------------------------------------------------


def _ollama_alive(base_url: str) -> bool:
    """Быстрый ping Ollama (1.5 с) для режима auto."""
    try:
        r = requests.get(f"{base_url.rstrip('/')}/api/tags", timeout=1.5)
        return r.ok
    except requests.RequestException:
        return False


def get_llm(settings: Settings | None = None) -> BaseLLM:
    """Выбор адаптера по LLM_PROVIDER: stub | ollama | gigachat | auto."""
    s = settings or get_settings()
    provider = (s.llm_provider or "stub").lower()

    if provider == "stub":
        return StubLLM()

    if provider == "ollama":
        return OllamaLLM(s.ollama_base_url, s.ollama_model, timeout=max(120, int(s.llm_timeout_sec)))

    if provider == "gigachat":
        return GigaChatLLM(
            s.gigachat_base_url,
            s.gigachat_client_id,
            s.gigachat_client_secret,
            api_key=s.gigachat_api_key,
            model=s.gigachat_model,
            timeout=max(60, int(s.llm_timeout_sec)),
        )

    # auto: ollama -> gigachat (если есть ключ) -> stub
    if _ollama_alive(s.ollama_base_url):
        return OllamaLLM(s.ollama_base_url, s.ollama_model, timeout=max(120, int(s.llm_timeout_sec)))
    if s.gigachat_client_id and s.gigachat_client_secret or s.gigachat_api_key:
        log.warning("auto: Ollama недоступен, переключаюсь на GigaChat")
        return GigaChatLLM(
            s.gigachat_base_url,
            s.gigachat_client_id,
            s.gigachat_client_secret,
            api_key=s.gigachat_api_key,
            model=s.gigachat_model,
            timeout=max(60, int(s.llm_timeout_sec)),
        )
    log.warning("auto: Ollama и GigaChat недоступны, использую StubLLM")
    return StubLLM()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    llm = get_llm()
    print("provider:", llm.name)
    print(llm.chat("Ты краткий ассистент.", "Скажи привет одним словом."))