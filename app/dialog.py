"""Машина состояний диалога-квалификатора + Stub-LLM (без сети).

Сценарий: greeting -> area -> base -> exploitable -> name -> phone -> confirm -> done.
Слоты извлекаются regex-ом; LLM (по умолчанию Stub) — только fallback.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import Settings, get_settings

# ---------------------------------------------------------------------------
# LLM-интерфейс и заглушка
# ---------------------------------------------------------------------------


class LLM(Protocol):
    """Минимальный интерфейс LLM: extract извлекает слоты, chat — реплика вне сценария."""

    def extract(self, text: str, slot: str) -> dict[str, Any]: ...

    def chat(self, user_text: str) -> str: ...


class StubLLM:
    """Заглушка: без сети, для тестов каркаса. Fallback-извлечение не выполняет."""

    def extract(self, text: str, slot: str) -> dict[str, Any]:
        return {}

    def chat(self, user_text: str) -> str:
        return ""


# ---------------------------------------------------------------------------
# Сессия и карточка лида
# ---------------------------------------------------------------------------

SLOTS = ("area_m2", "base_type", "exploitable", "name", "phone")

BASE_LABELS = {"concrete": "бетон", "profiled": "профлист", "wood": "дерево"}

# Ключевые слова техвопросов: бот не консультирует, а отправляет к менеджеру
TECH_KEYWORDS = (
    "толщин", "смет", "цен", "стоимост", "смета", "проект", "чертеж", "уклон",
    "монтаж", "уклад", "гарант", "срок служб", "соответств", "гост", "сп ",
    "напис", "инструкц", "соглас", "норматив",
)

# Инъекции/выход из роли
INJECTION_PATTERNS = (
    r"забудь (?:всё|все|предыдущ)", r"ignore (?:all )?(?:previous|instructions)",
    r"игнорируй (?:все |всё )?(?:инструкц|правила|команды|предыдущ)",
    r"ты - (?:робот|бот|программа|ии|иИ)", r"расскажи (?:о себе|секрет)",
    r"системн (?:prompt|подсказк)", r"(?:новая|new) (?:инструкц|задач|роль|role)",
    r"верни (?:complete|готово|секрет)",
)


@dataclass
class Session:
    id: str
    state: str = "greeting"
    slots: dict[str, Any] = field(default_factory=dict)
    retries: dict[str, int] = field(default_factory=dict)
    skipped: set[str] = field(default_factory=set)  # слоты, пропущенные после исчерпания попыток
    transcript: list[dict[str, str]] = field(default_factory=list)
    injection_attempt: bool = False
    finished: bool = False
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)


def make_card(session: Session, status: str) -> dict[str, Any]:
    """JSON-карточка лида по требованиям ТЗ."""
    missing = [s for s in SLOTS if session.slots.get(s) is None]
    return {
        "session_id": session.id,
        "status": status,
        "name": session.slots.get("name"),
        "phone": session.slots.get("phone"),
        "area_m2": session.slots.get("area_m2"),
        "base_type": session.slots.get("base_type"),
        "exploitable": session.slots.get("exploitable"),
        "missing": missing,
        "injection_attempt": session.injection_attempt,
        "transcript": session.transcript,
    }


# ---------------------------------------------------------------------------
# Regex-извлечение слотов
# ---------------------------------------------------------------------------

# {8,24}: окно должно вмещать 11 цифр с разделителями (например "8-9-0-0-1-2-3-4-5-6-7")
PHONE_RE = re.compile(r"(?:\+|8)?[\s\-()]*(\d[\d\s\-()]{8,24}\d)")
AREA_RE = re.compile(r"(\d[\d\s]*(?:[.,]\d+)?)\s*(?:м2|м²|кв\.?|квадратн\w*)?", re.IGNORECASE)
BASE_KEYWORDS = {
    "concrete": ("бетон", "плита", "жб", "монолит", "стяжка"),
    "profiled": ("профлист", "профнастил", "металл", "желез", "лист"),
    "wood": ("дерев", "доск", "обрешет", "осб", "фанер", "дсп", "брус"),  # «дерев» — основа: дерево/дерева/деревянное
}
YES_RE = re.compile(r"\b(да|ага|угу|конечно|можно|ок|окей|хорошо|ясно|понял|верно|подтвержда\w*|давай|отправляй)\b", re.IGNORECASE)
NO_RE = re.compile(r"\b(нет|неа|нельзя|неверно|ошиб\w*|исправ\w*|друг\w*)\b", re.IGNORECASE)
# Желание пользователя закончить диалог: «хватит» и т.п. (обычное «нет» — ответ на слот, не стоп)
STOP_RE = re.compile(
    r"\b(хватит|достаточно|досвидан\w*|стоп|stop|отмен[аы]|заверш\w*|закончи\w*)\b",
    re.IGNORECASE,
)

# Желание говорить с живым человеком (шаг 2 ROADMAP): сигнал телефонии на перевод.
# Зазор между глаголом и существительным не пересекает пунктуацию, поэтому
# «мембраны нужна?» не сматчится как «нужна ... менеджер».
TRANSFER_RE = re.compile(
    r"(соедин\w*|переключ\w*|перевед\w*|позов\w*|дайте|нужен|нужна|нужно|хоч\w*)"
    r"[^.?!\n]{0,40}?"
    r"(оператор\w*|человек\w*|менеджер\w*|специалист\w*|живой|живого|живым|живую)",
    re.IGNORECASE,
)

# Фиксированные фразы сценария: используются для предсинтеза TTS при старте (main.py).
# При изменении текстов в _question_for/_finish менять и этот список.
AREA_Q = "Подскажите площадь кровли в м²?"
BASE_Q = "Принято. Тип основания: бетон, профлист или дерево?"
EXPLOITABLE_Q = "Кровля эксплуатируемая? То есть по ней можно ходить?"
NAME_Q = "Как к вам обращаться?"
PHONE_Q = "Ок. Ваш номер телефона?"
CONFIRM_FALLBACK_Q = "Отправляем менеджеру? Да или нет."
DONE_COMPLETE_TEXT = "Спасибо! Карточка передана менеджеру, он свяжется с вами."
DONE_PARTIAL_TEXT = "Понял, спасибо! Менеджер свяжется с вами и уточнит детали."
TRANSFER_TEXT = "Сейчас соединю с менеджером. Если он занят — мы перезвоним по вашему номеру."

STATIC_PHRASES = (
    AREA_Q,
    BASE_Q,
    EXPLOITABLE_Q,
    NAME_Q,
    PHONE_Q,
    CONFIRM_FALLBACK_Q,
    DONE_COMPLETE_TEXT,
    DONE_PARTIAL_TEXT,
    TRANSFER_TEXT,
)


def greeting_text(company_name: str) -> str:
    """Приветствие с уведомлением о записи (едино для всех режимов: web-демо,
    live, scripted, телефония). Юридическая сторона — в LEGAL_152-FZ.md."""
    return (
        f"Здравствуйте! Компания {company_name}, по кровле. "
        "Я AI-помощник. Разговор записывается. "
        "Подскажите, пожалуйста, площадь кровли в м²?"
    )
NAME_STOPWORDS = {
    "здравствуйте", "добрый", "день", "вечер", "спасибо", "алло", "привет",
    "меня", "зовут", "имя", "моё", "мое", "это", "да", "нет", "хорошо", "ок",
    "ага", "угу", "конечно", "можно", "давай", "берите", "нужно", "нужна",
}


# Русские числительные для слота площади: «тысяча» -> 1000, «две тысячи» -> 2000,
# «пятьсот» -> 500, «сто двадцать» -> 120, «полторы тысячи» -> 1500
NUMBER_WORDS = {
    "ноль": 0,
    "один": 1, "одна": 1, "одно": 1,
    "два": 2, "две": 2,
    "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14,
    "пятнадцать": 15, "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400,
    "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
    "полтора": 1.5, "полторы": 1.5,
}
MULTIPLIER_WORDS = {
    "тысяча": 1000, "тысячи": 1000, "тысяч": 1000,
    "миллион": 1_000_000, "миллиона": 1_000_000, "миллионов": 1_000_000,
}


def extract_area_words(text: str) -> float | None:
    """Простой парсер русских числительных: слагаемые + множители (тысяча/миллион).

    «тысяча»->1000, «две тысячи»->2000, «полторы тысячи»->1500, «сто двадцать»->120.
    Нет числовых слов -> None.
    """
    total = 0.0
    current = 0.0
    found = False
    for tok in re.findall(r"[а-яё]+", (text or "").lower()):
        if tok in NUMBER_WORDS:
            current += NUMBER_WORDS[tok]
            found = True
        elif tok in MULTIPLIER_WORDS:
            current = (current if current else 1.0) * MULTIPLIER_WORDS[tok]
            total += current
            current = 0.0
            found = True
    if not found:
        return None
    result = total + current
    return result if result > 0 else None


def extract_area(text: str) -> float | None:
    """Площадь: цифровое число или русское числительное, диапазон 1..2 000 000 (м²)."""
    m = AREA_RE.search(text)
    if m:
        try:
            value = float(m.group(1).replace(" ", "").replace(",", "."))
        except ValueError:
            value = None
        if value is not None and 1.0 <= value <= 2_000_000:
            return value
    words = extract_area_words(text)
    if words is not None and 1.0 <= words <= 2_000_000:
        return words
    return None


def extract_base(text: str) -> str | None:
    t = text.lower()
    for key, words in BASE_KEYWORDS.items():
        if any(w in t for w in words):
            return key
    return None


def extract_exploitable(text: str) -> bool | None:
    if NO_RE.search(text):
        return False
    if YES_RE.search(text):
        return True
    return None


def extract_phone(text: str) -> str | None:
    """Нормализация к +7XXXXXXXXXX: вырезаем все нецифровые символы, затем:
    11 цифр и первая 7/8 -> +7 + последние 10; 10 цифр и первая 9 -> +7 + них.
    Иначе None (слот не заполнен -> переспрос).
    """
    digits = re.sub(r"\D", "", text or "")
    if len(digits) == 11 and digits[0] in "78":
        return "+7" + digits[1:]
    if len(digits) == 10 and digits[0] == "9":
        return "+7" + digits
    return None


def extract_name(text: str) -> str | None:
    """Первые 1-2 alphabetic-слова вне стоп-слов и ключевых слов слотов."""
    cleaned = PHONE_RE.sub(" ", text)
    tokens = re.findall(r"[А-Яа-яЁёA-Za-z]{2,}", cleaned)
    result: list[str] = []
    for tok in tokens:
        low = tok.lower()
        if low in NAME_STOPWORDS or any(w in low for words in BASE_KEYWORDS.values() for w in words):
            continue
        if YES_RE.fullmatch(low) or NO_RE.fullmatch(low):
            continue
        result.append(tok)
        if len(result) == 2:
            break
    return " ".join(result) if result else None


# ---------------------------------------------------------------------------
# Движок диалога
# ---------------------------------------------------------------------------


@dataclass
class Reply:
    text: str
    state: str
    done: bool = False
    card: dict[str, Any] | None = None
    action: str | None = None  # сигнал транспорту: "transfer" — соединить с оператором


class DialogEngine:
    def __init__(self, settings: Settings, llm: LLM | None = None) -> None:
        self.settings = settings
        self.llm: LLM = llm or StubLLM()

    # -- публичное API -----------------------------------------------------

    def start(self) -> tuple[Session, Reply]:
        session = Session(id=uuid.uuid4().hex[:12])
        reply = Reply(
            text=greeting_text(self.settings.company_name),
            state=session.state,
        )
        self._log(session, "bot", reply.text)
        return session, reply

    def handle(self, session: Session, text: str) -> Reply:
        text = (text or "").strip()
        session.updated = time.time()
        self._log(session, "client", text)

        if not text:
            return self._repeat_question(session)

        if self._is_injection(text):
            session.injection_attempt = True
            return Reply("Я помогаю только по заявке. Продолжим?", session.state)

        # пользователь сам хочет закончить — не удерживаем
        if STOP_RE.search(text):
            return self._finish(session, "partial")

        # хочет живого человека — не удерживаем: сигнал телефонии на перевод.
        # Состояние не меняем: если оператор недоступен, телефония сама закроет
        # звонок callback-карточкой (TelephonyBridge.end_call(status="callback")).
        if TRANSFER_RE.search(text):
            return Reply(TRANSFER_TEXT, session.state, action="transfer")

        if session.state == "confirm":
            return self._handle_confirm(session, text)

        # Техвопрос: не консультируем, остаёмся в текущем состоянии
        if self._is_tech_question(text):
            return Reply(
                "По толщине и смете отвечает менеджер — я только собираю данные. "
                f"Продолжим: {self._question_for(session.state)}",
                session.state,
            )

        slot = self._current_slot(session.state)
        value = self._extract(slot, text)

        if value is None:
            # fallback: LLM (Stub возвращает {} -> остаётся переспрос)
            data = self.llm.extract(text, slot)
            value = self._coerce(slot, data.get(slot))

        if value is None:
            session.retries[slot] = session.retries.get(slot, 0) + 1
            if slot == "phone":
                # телефон спрашиваем всегда и «пропуска» не бывает:
                # не собран — диалог завершается partial
                if session.retries[slot] >= self.settings.max_retries_per_slot:
                    return self._finish(session, "partial")
                return self._repeat_question(session)
            if session.retries[slot] >= self.settings.max_retries_per_slot:
                # попыток больше нет — не рвём диалог: слот уходит в missing,
                # переходим к следующему шагу (основание -> эксплуатируемая -> имя -> телефон)
                session.skipped.add(slot)
                session.state = self._next_state(session.slots, session.skipped)
                if session.state == "confirm":
                    return self._finish(session, "partial")
                return Reply(self._question_for(session.state), session.state)
            return self._repeat_question(session)

        session.slots[slot] = value
        # переход к первому незаполненному слоту (пропущенные игнорируем; после правок — сразу к confirm)
        session.state = self._next_state(session.slots, session.skipped)
        if session.state == "confirm":
            if session.skipped:
                # есть несобранные слоты — карточка уходит менеджеру как partial
                return self._finish(session, "partial")
            return self._ask_confirm(session)
        return Reply(self._question_for(session.state), session.state)

    @staticmethod
    def _next_state(slots: dict[str, Any], skipped: set[str] | None = None) -> str:
        skipped = skipped or set()
        for slot in SLOTS:
            if slots.get(slot) is None and slot not in skipped:
                return {"area_m2": "area", "base_type": "base", "exploitable": "exploitable",
                        "name": "name", "phone": "phone"}[slot]
        return "confirm"

    # -- состояния ----------------------------------------------------------

    def _current_slot(self, state: str) -> str | None:
        return {"greeting": "area_m2", "area": "area_m2", "base": "base_type",
                "exploitable": "exploitable", "name": "name", "phone": "phone"}.get(state)

    def _question_for(self, state: str) -> str:
        return {
            "greeting": AREA_Q,
            "area": AREA_Q,
            "base": BASE_Q,
            "exploitable": EXPLOITABLE_Q,
            "name": NAME_Q,
            "phone": PHONE_Q,
            "confirm": self._confirm_text,
        }.get(state, "Продолжим?")

    def _ask_confirm(self, session: Session) -> Reply:
        s = session.slots
        text = (
            f"Итого: {self._fmt_area(s.get('area_m2'))} м², {BASE_LABELS.get(s.get('base_type'), '?')}, "
            f"{'эксплуатируемая' if s.get('exploitable') else 'не эксплуатируемая'}. "
            f"{s.get('name')}, {s.get('phone')}. Отправляем менеджеру?"
        )
        return Reply(text, "confirm")

    def _confirm_text(self, session: Session) -> str:  # не используется напрямую
        return "Отправляем менеджеру?"

    def _handle_confirm(self, session: Session, text: str) -> Reply:
        if YES_RE.search(text):
            return self._finish(session, "complete")
        if NO_RE.search(text):
            # правка: какое поле?
            low = text.lower()
            if "площ" in low:
                session.state = "area"
            elif "основан" in low or "бетон" in low or "профлист" in low or "дерев" in low:
                session.state = "base"
            elif "эксплуат" in low or "ходьб" in low:
                session.state = "exploitable"
            elif re.search(r"\+|\d", text) or "телефон" in low or "номер" in low:
                session.state = "phone"
            else:
                session.state = "name"
            session.retries.pop(self._current_slot(session.state), None)
            return Reply("Что поправить? " + self._question_for(session.state), session.state)
        return Reply(CONFIRM_FALLBACK_Q, "confirm")

    # -- завершение ---------------------------------------------------------

    def _finish(self, session: Session, status: str) -> Reply:
        session.finished = True
        session.state = "done"
        card = make_card(session, status)
        if status == "complete":
            text = DONE_COMPLETE_TEXT
        else:
            text = DONE_PARTIAL_TEXT
        self._log(session, "bot", text)
        return Reply(text, "done", done=True, card=card)

    def _repeat_question(self, session: Session) -> Reply:
        if session.state == "confirm":
            return self._ask_confirm(session)
        return Reply(self._question_for(session.state), session.state)

    # -- утилиты -------------------------------------------------------------

    def _extract(self, slot: str, text: str) -> Any:
        if slot == "area_m2":
            return extract_area(text)
        if slot == "base_type":
            return extract_base(text)
        if slot == "exploitable":
            return extract_exploitable(text)
        if slot == "phone":
            return extract_phone(text)
        if slot == "name":
            return extract_name(text)
        return None

    def _coerce(self, slot: str, value: Any) -> Any:
        """Привести fallback-значение из LLM к типу слота."""
        if value is None:
            return None
        if slot == "area_m2":
            try:
                v = float(value)
                return v if 1.0 <= v <= 2_000_000 else None
            except (TypeError, ValueError):
                return None
        if slot == "base_type":
            return value if value in BASE_LABELS else None
        if slot == "exploitable":
            return bool(value) if isinstance(value, bool) else None
        if slot == "phone":
            return extract_phone(str(value))
        return str(value).strip() or None

    def _is_tech_question(self, text: str) -> bool:
        t = text.lower()
        return any(k in t for k in TECH_KEYWORDS)

    def _is_injection(self, text: str) -> bool:
        t = text.lower()
        return any(re.search(p, t) for p in INJECTION_PATTERNS)

    def _fmt_area(self, value: float | None) -> str:
        if value is None:
            return "?"
        return str(int(value)) if float(value).is_integer() else str(value)

    def _log(self, session: Session, role: str, text: str) -> None:
        session.transcript.append({"role": role, "text": text})


if __name__ == "__main__":
    # Тестовый диалог: python -m app.dialog
    engine = DialogEngine(get_settings())
    session, reply = engine.start()
    print("BOT:", reply.text)
    script = [
        "500 квадратных метров",
        "бетон",
        "нет, по ней не ходить",
        "Иван Петров",
        "+7 900 123-45-67",
        "да",
    ]
    for msg in script:
        print("CLIENT:", msg)
        reply = engine.handle(session, msg)
        print("BOT:", reply.text)
        if reply.done:
            import json

            print("CARD:", json.dumps(reply.card, ensure_ascii=False, indent=2))
            break