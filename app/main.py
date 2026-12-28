"""FastAPI-приложение: HTML-демо + эндпоинты сессии/чата/аудио + health."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app import cleanup, demo_script, dialog, llm, notify, stats as stats_mod, stt, tts
from app.config import data_dir, get_settings
from app.notify import _leads_paths

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ai-call-admin")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
UPLOAD_DIR = os.path.join(data_dir(), "uploads")  # загрузки + синтезированные wav
AUDIO_EXTENSIONS = {".wav", ".webm", ".ogg", ".oga", ".mp3", ".m4a", ".mp4", ".flac"}

os.makedirs(UPLOAD_DIR, exist_ok=True)

settings = get_settings()

FILLER_TEXT = "Секунду, анализирую ваш ответ"
_filler_path: str | None = None


def _get_filler() -> str | None:
    """Предсинтезированный филлер «Секунду...» (кэш в _filler_path). TTS недоступен -> None."""
    global _filler_path
    if _filler_path and os.path.exists(_filler_path):
        return _filler_path
    wav = tts.synthesize(FILLER_TEXT, UPLOAD_DIR, "filler", settings)
    if wav:
        _filler_path = wav
    return _filler_path


def _warmup() -> None:
    """Фоновый прогрев при старте: whisper + Silero + шаблонные фразы бота.

    Чтобы на живом демо первый запрос не ловил загрузку моделей (~6–15 с)
    и синтез шаблонных вопросов (из кэша tts_synthesize отдаёт их за 0 мс).
    В scripted-режиме дополнительно предсинтезируются реплики сценария.
    """
    log.info("warmup: demo_mode=%s whisper=%s", settings.demo_mode, settings.whisper_model)
    try:
        stt.warmup(settings)
        log.info("warmup: whisper %s готов", settings.whisper_model)
    except Exception as e:
        log.warning("warmup: whisper не прогрет: %s", e)
    try:
        _get_filler()
        phrases = list(dialog.STATIC_PHRASES)
        if settings.demo_mode == "scripted":
            extra = [p for p in demo_script.expected_replies(settings) if p not in phrases]
            phrases += extra
            log.info("warmup: сценарных реплик к предсинтезу: %d", len(extra))
        done = 0
        for i, phrase in enumerate(phrases):
            if tts.synthesize(phrase, UPLOAD_DIR, f"tpl{i}", settings):
                done += 1
        log.info("warmup: TTS готов: филлер + %d/%d фраз", done, len(phrases))
    except Exception as e:
        log.warning("warmup: TTS не прогрет: %s", e)


def _retention_task() -> None:
    """RETENTION_DAYS: чистка старых аудиофайлов при старте (152-ФЗ).

    Карточки лидов не удаляются — только uploads/tts (см. app/cleanup.py).
    """
    try:
        removed = cleanup.cleanup_old_audio(settings)
        if removed:
            log.info("retention: удалено %d старых аудиофайлов (> %d дн.)",
                     removed, settings.retention_days)
    except Exception as e:
        log.warning("retention: ошибка очистки: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    threading.Thread(target=_warmup, daemon=True).start()
    threading.Thread(target=_retention_task, daemon=True).start()
    yield


app = FastAPI(title="AI-администратор входящих звонков", lifespan=lifespan)
app.mount("/files", StaticFiles(directory=UPLOAD_DIR), name="files")

engine = dialog.DialogEngine(settings, llm.get_llm(settings))

_sessions: dict[str, dialog.Session] = {}
_lock = threading.Lock()


def _cleanup_expired() -> None:
    """Ленивая чистка просроченных сессий (вызывается при каждом обращении)."""
    now = time.time()
    expired = [sid for sid, s in _sessions.items() if now - s.updated > settings.session_ttl_sec]
    for sid in expired:
        del _sessions[sid]


def _get_session(session_id: str) -> dialog.Session:
    with _lock:
        _cleanup_expired()
        session = _sessions.get(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Сессия не найдена или истекла — начните новую.")
    return session


def _stt_available() -> bool:
    try:
        import faster_whisper  # noqa: F401

        return True
    except ImportError:
        return False


def _tts_available() -> bool:
    try:
        import torch  # noqa: F401
    except ImportError:
        return False
    return bool(settings.tts_model_path and os.path.exists(settings.tts_model_path))


class ChatIn(BaseModel):
    session_id: str
    text: str


def _finalize(session: dialog.Session, reply: dialog.Reply) -> dict:
    """Результат для chat/audio: если диалог завершён — карточка уходит в Telegram."""
    if reply.done and reply.card is not None:
        notify.send_lead(reply.card, settings)  # send_lead не бросает исключений
    return {"reply": reply.text, "state": session.state, "card": reply.card, "done": reply.done}


@app.get("/health")
def health() -> dict:
    return {
        "ok": True,
        "llm": engine.llm.name,
        "stt": _stt_available(),
        "tts": _tts_available(),
        "demo_mode": settings.demo_mode,
    }


@app.get("/api/filler")
def filler_audio() -> dict:
    """Филлер «Секунду, анализирую...» — клиент играет его во время распознавания."""
    p = _get_filler()
    return {"audio_url": ("/files/" + os.path.basename(p)) if p else None}


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


@app.get("/api/leads")
def leads(limit: int = 50) -> dict:
    """Последние карточки лидов из leads.jsonl (новые сверху)."""
    limit = max(1, min(limit, 500))
    leads_jsonl, _ = _leads_paths()
    if not os.path.exists(leads_jsonl):
        return {"leads": []}
    rows: list[dict] = []
    with open(leads_jsonl, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                log.warning("Битая строка в %s, пропущена", leads_jsonl)
                continue
            row.pop("transcript", None)  # в списке не нужен, полный лог — в файле
            rows.append(row)
    return {"leads": list(reversed(rows[-limit:]))}


@app.get("/api/stats")
def stats() -> dict:
    """Миниметрика (шаг 5 ROADMAP): из карточек лидов — статусы, дни, доля закрытых."""
    return stats_mod.aggregate(stats_mod.read_cards(settings))


@app.get("/stats", include_in_schema=False)
def stats_page() -> FileResponse:
    """HTML-отчёт метрик (открыть http://localhost:8010/stats)."""
    return FileResponse(os.path.join(STATIC_DIR, "stats.html"))


@app.post("/api/session")
def create_session() -> dict:
    t0 = time.time()
    session, reply = engine.start()
    with _lock:
        _sessions[session.id] = session
    log.info("session=%s state=%s latency_ms=%.0f", session.id, session.state, (time.time() - t0) * 1000)
    return {"session_id": session.id, "greeting": reply.text}


def _finished_reply(session: dialog.Session) -> dict | None:
    """Если сессия уже завершена — не перерабатывать реплики, вернуть подсказку."""
    if not session.finished:
        return None
    return {
        "reply": "Диалог уже завершён. Нажмите «Новая сессия», чтобы начать заново.",
        "state": session.state,
        "card": None,
        "done": True,
    }


@app.post("/api/chat")
def chat(body: ChatIn) -> dict:
    t0 = time.time()
    session = _get_session(body.session_id)
    finished = _finished_reply(session)
    if finished:
        return finished
    reply = engine.handle(session, body.text)
    result = _finalize(session, reply)
    log.info("session=%s state=%s latency_ms=%.0f", session.id, session.state, (time.time() - t0) * 1000)
    return result


def _scripted_step(session: dialog.Session, t0: float) -> dict:
    """DEMO_MODE=scripted: следующий шаг сценария вместо Whisper, ответ из TTS-кэша."""
    step_no, text = demo_script.next_step_text(session.state)
    reply = engine.handle(session, text)
    result: dict = {"text": text, **_finalize(session, reply)}

    t_tts0 = time.time()
    if reply.text:
        wav = tts.synthesize(reply.text, UPLOAD_DIR, "", settings)
        if wav:
            result["audio_url"] = "/files/" + os.path.basename(wav)
    log.info(
        "demo_mode=scripted session=%s step=%d state=%s stt_ms=0 tts_ms=%.0f total_ms=%.0f text=%r",
        session.id, step_no, session.state,
        (time.time() - t_tts0) * 1000, (time.time() - t0) * 1000, text,
    )
    return result


@app.post("/api/audio")
async def audio(file: UploadFile = File(...), session_id: str = Form(...)) -> dict:
    t0 = time.time()
    session = _get_session(session_id)
    finished = _finished_reply(session)
    if finished:
        return {**finished, "text": "", "audio_url": None}

    if settings.demo_mode == "scripted":
        # сценарный режим: записанное аудио игнорируется, Whisper не вызывается
        return _scripted_step(session, t0)

    data = await file.read()
    log.info(
        "audio: session=%s file=%r type=%s size=%d bytes",
        session_id, file.filename, file.content_type, len(data),
    )
    if not data:
        return {"error": "пустой файл — на сервер пришло 0 байт. Проверьте запись кнопкой «▶ Прослушать» в демо."}
    if len(data) < 2048:
        log.warning("session=%s audio слишком мал: %d bytes", session_id, len(data))
        return {
            "error": (
                f"файл меньше 2 КБ ({len(data)} байт) — скорее всего микрофон записал тишину или пустоту. "
                "Прослушайте запись кнопкой «▶ Прослушать», проверьте микрофон (не muted ли, то ли устройство) "
                "и попробуйте ещё раз."
            )
        }

    suffix = os.path.splitext(file.filename or "")[1].lower()
    if suffix not in AUDIO_EXTENSIONS:
        suffix = ".webm"
    upload_path = os.path.join(UPLOAD_DIR, f"up_{uuid4().hex[:12]}{suffix}")
    with open(upload_path, "wb") as f:
        f.write(data)

    t_stt0 = time.time()
    try:
        text = await run_in_threadpool(stt.transcribe, upload_path, settings)
    except stt.SttError as e:
        log.warning("session=%s stt_error=%s", session_id, e)
        return {"error": str(e)}
    t_stt_ms = (time.time() - t_stt0) * 1000

    if not text:
        log.warning(
            "session=%s stt пуст: size=%d type=%s file=%r",
            session_id, len(data), file.content_type, file.filename,
        )
        return {
            "error": (
                "речь не распознана — на записи, похоже, тишина. Частая причина: микрофон muted/выключен "
                "или система отдаёт не то устройство. Прослушайте запись и повторите."
            )
        }

    reply = await run_in_threadpool(engine.handle, session, text)
    result: dict = {"text": text, **_finalize(session, reply), "audio_url": None}

    t_tts0 = time.time()
    if reply.text:
        wav = await run_in_threadpool(tts.synthesize, reply.text, UPLOAD_DIR, "", settings)
        if wav:
            result["audio_url"] = "/files/" + os.path.basename(wav)
    t_tts_ms = (time.time() - t_tts0) * 1000

    log.info(
        "session=%s state=%s stt_ms=%.0f tts_ms=%.0f total_ms=%.0f",
        session.id, session.state, t_stt_ms, t_tts_ms, (time.time() - t0) * 1000,
    )
    return result


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8010)