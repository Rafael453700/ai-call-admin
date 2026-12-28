"""Мост телефонии: входящий звонок -> сессия бота -> карточка лида.

Транспорт-независим: мост знает только три события звонка (старт, реплика
клиента, завершение) и не зависит от того, как телефония их доставляет
(Asterisk AGI/ARI, SIP, webhook). Адаптер AGI/ARI добавляется на шаге 7
ROADMAP (реальный стенд); для разработки и тестов любой транспорт вызывает
методы моста напрямую.

STT/TTS/доставка карточки инъектируемы (stt_fn/tts_fn/on_card) — быстрые и
детерминированные тесты; по умолчанию используются настоящие app.stt /
app.tts / app.notify / app.llm. Мост не бросает исключений в телефонию:
ошибки логируются и возвращаются в результате, звонокживает дальше.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from uuid import uuid4

from app import dialog, notify
from app import llm as llm_mod
from app import stt as stt_mod
from app import tts as tts_mod
from app.config import Settings, data_dir, get_settings

log = logging.getLogger(__name__)


@dataclass
class Call:
    """Один входящий звонок: сессия диалога + состояние жизненного цикла."""

    id: str
    caller: str = ""
    session: dialog.Session | None = None
    turns: int = 0
    card_delivered: bool = False
    finished: bool = False
    started: float = field(default_factory=time.time)


class TelephonyBridge:
    """Жизненный цикл звонка: start_call -> handle_utterance/handle_audio -> end_call.

    Потокобезопасен на уровне реестра звонков (телефония = параллельные вызовы);
    состояние отдельного звонка обрабатывает один рабочий поток транспорта.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        llm: dialog.LLM | None = None,
        stt_fn=None,
        tts_fn=None,
        on_card=None,
        audio_dir: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.engine = dialog.DialogEngine(
            self.settings, llm if llm is not None else llm_mod.get_llm(self.settings)
        )
        self._stt = stt_fn or (lambda path: stt_mod.transcribe(path, self.settings))
        self._audio_dir = audio_dir or os.path.join(data_dir(self.settings), "uploads")
        self._tts = tts_fn or (
            lambda text, cid: tts_mod.synthesize(text, self._audio_dir, cid, self.settings)
        )
        self._on_card = on_card or (lambda card: notify.send_lead(card, self.settings))
        self._calls: dict[str, Call] = {}
        self._lock = threading.Lock()
        try:
            os.makedirs(self._audio_dir, exist_ok=True)
        except OSError as e:
            log.warning("Не удалось создать каталог аудио %s: %s", self._audio_dir, e)

    # -- публичное API -------------------------------------------------------

    def start_call(self, call_id: str | None = None, caller: str = "") -> dict:
        """Входящий звонок: создать сессию, поприветствовать, озвучить.

        -> {"call_id", "greeting", "audio_url"}
        """
        t0 = time.time()
        cid = call_id or uuid4().hex[:12]
        session, reply = self.engine.start()
        with self._lock:
            if cid in self._calls:
                log.warning("call=%s дубль id от телефонии — заменяю сессию", cid)
            self._calls[cid] = Call(id=cid, caller=caller, session=session)
        audio_url = self._speak(reply.text, cid)
        log.info(
            "call=%s started caller=%s state=%s total_ms=%.0f",
            cid, notify.mask_phone(caller), session.state, (time.time() - t0) * 1000,
        )
        return {"call_id": cid, "greeting": reply.text, "audio_url": audio_url}

    def handle_utterance(self, call_id: str, text: str) -> dict:
        """Реплика клиента (текстовый канал).

        -> {"reply", "state", "done", "card"}; при жёстком потолке реплик
        (MAX_TURNS) — карточка со status=timeout и done=True.
        """
        call = self._get_call(call_id)
        if call is None:
            return {"error": f"звонок {call_id} не найден или истёк", "reply": None,
                    "state": None, "done": False, "card": None}
        if call.finished:
            return {"reply": "Звонок уже завершён.", "state": "done", "card": None, "done": True}
        t0 = time.time()
        call.turns += 1
        reply = self.engine.handle(call.session, text)
        result = self._finalize(call, reply)
        if not result["done"] and call.turns >= self.settings.max_turns:
            card = dialog.make_card(call.session, "timeout")
            self._deliver_card(call, card)
            result = {"reply": dialog.DONE_PARTIAL_TEXT, "state": "done", "card": card,
                      "done": True, "timeout": True, "action": None}
        log.info(
            "call=%s state=%s turns=%d done=%s total_ms=%.0f",
            call_id, result.get("state"), call.turns, result.get("done"),
            (time.time() - t0) * 1000,
        )
        return result

    def handle_audio(self, call_id: str, audio_path: str) -> dict:
        """Реплика клиента (аудиофайл): STT -> диалог -> TTS ответа.

        -> {"text", "reply", "state", "done", "card", "audio_url"};
        при ошибке STT или пустом распознавании — {"error", ...}, звонок жив.
        """
        call = self._get_call(call_id)
        if call is None:
            return {"error": f"звонок {call_id} не найден или истёк", "text": "",
                    "reply": None, "state": None, "done": False, "card": None,
                    "audio_url": None}
        if call.finished:
            return {"text": "", "reply": "Звонок уже завершён.", "state": "done",
                    "card": None, "done": True, "audio_url": None}
        t0 = time.time()
        t_stt = time.time()
        try:
            text = self._stt(audio_path)
        except Exception as e:
            log.warning("call=%s stt_error=%s", call_id, e)
            return {"error": f"ошибка распознавания речи: {e}", "text": "", "reply": None,
                    "state": call.session.state if call.session else None,
                    "done": False, "card": None, "audio_url": None}
        t_stt_ms = (time.time() - t_stt) * 1000
        if not text:
            log.warning("call=%s stt пуст: %r", call_id, audio_path)
            return {"error": "речь не распознана (тишина/шум)", "text": "", "reply": None,
                    "state": call.session.state if call.session else None,
                    "done": False, "card": None, "audio_url": None}
        result = self.handle_utterance(call_id, text)
        t_tts = time.time()
        wav = self._speak(result.get("reply"), call_id) if result.get("reply") else None
        result["text"] = text
        result["audio_url"] = wav
        log.info(
            "call=%s stt_ms=%.0f tts_ms=%.0f total_ms=%.0f",
            call_id, t_stt_ms, (time.time() - t_tts) * 1000, (time.time() - t0) * 1000,
        )
        return result

    def end_call(self, call_id: str, reason: str = "hangup", status: str = "timeout") -> dict:
        """Завершение звонка (положил трубку/перевод/сбой): если карточка не
        доставлялась раньше — доставить карточку с указанным статусом
        (по умолчанию "timeout"; "callback" — оператор недоступен, нужен
        обратный звонок).

        Для callback без собранного телефона в карточку добавляется номер
        caller от телефонии — иначе перезванивать некому.
        -> {"delivered", "status", "card"}
        """
        call = self._get_call(call_id)
        if call is None:
            return {"delivered": False, "status": "unknown_call", "card": None}
        if call.card_delivered:
            return {"delivered": False, "status": "already_delivered", "card": None}
        card = dialog.make_card(call.session, status)
        if status == "callback" and not card.get("phone") and call.caller:
            card["caller"] = call.caller
        self._deliver_card(call, card)
        log.info("call=%s ended reason=%s card=%s", call_id, reason, status)
        return {"delivered": True, "status": status, "card": card}

    # -- внутреннее ----------------------------------------------------------

    def _get_call(self, call_id: str) -> Call | None:
        with self._lock:
            self._cleanup_expired()
            return self._calls.get(call_id)

    def _cleanup_expired(self) -> None:
        now = time.time()
        ttl = self.settings.session_ttl_sec
        expired = [
            cid for cid, c in self._calls.items()
            if now - (c.session.updated if c.session else c.started) > ttl
        ]
        for cid in expired:
            del self._calls[cid]

    def _finalize(self, call: Call, reply: dialog.Reply) -> dict:
        if reply.done and reply.card is not None:
            self._deliver_card(call, reply.card)
        return {"reply": reply.text, "state": reply.state, "card": reply.card,
                "done": reply.done, "action": reply.action}

    def _deliver_card(self, call: Call, card: dict) -> None:
        call.card_delivered = True
        call.finished = True
        ok = False
        try:
            ok = bool(self._on_card(card))
        except Exception as e:
            log.warning("call=%s ошибка доставки карточки: %s", call.id, e)
        log.info(
            "call=%s card status=%s phone=%s delivered=%s",
            call.id, card.get("status"), notify.mask_phone(card.get("phone")), ok,
        )

    def _speak(self, text: str | None, call_id: str) -> str | None:
        if not text:
            return None
        try:
            return self._tts(text, call_id)
        except Exception as e:
            log.warning("call=%s tts_error=%s", call_id, e)
            return None