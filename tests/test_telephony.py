"""Тесты телефонного моста: смоделированные звонки на инъектируемых заглушках.

Реальные STT/TTS/CRM не вызываются: stt_fn/tts_fn/on_card подменяются,
поэтому тесты быстрые и детерминированные (без whisper/torch/сети).
"""

from app.config import Settings
from app.dialog import StubLLM
from app.stt import SttError
from app.telephony import TelephonyBridge

SCRIPT = [
    "500 квадратных метров",
    "бетон",
    "нет, по ней не ходить",
    "Иван Петров",
    "8 900 123-45-67",
    "да",
]


def make_bridge(tmp_path, settings=None, stt_fn=None):
    """Мост с заглушками: tts -> фиктивная ссылка, on_card -> копилка карточек."""
    cards = []
    bridge = TelephonyBridge(
        settings=settings or Settings(company_name="Тест-Ко"),
        llm=StubLLM(),
        stt_fn=stt_fn or (lambda path: ""),
        tts_fn=lambda text, cid: f"fake://{cid}/{len(text)}",
        on_card=lambda card: cards.append(card) or True,
        audio_dir=str(tmp_path / "audio"),
    )
    return bridge, cards


def test_full_call_text(tmp_path):
    """Полный звонок текстом: карточка complete, доставлена ровно один раз."""
    bridge, cards = make_bridge(tmp_path)
    start = bridge.start_call(caller="+79001234567")
    assert start["call_id"]
    assert "AI-помощник" in start["greeting"]
    assert start["audio_url"]  # приветствие озвучено (заглушка TTS)

    cid = start["call_id"]
    result = None
    for line in SCRIPT:
        result = bridge.handle_utterance(cid, line)

    assert result["done"] is True
    card = result["card"]
    assert card["status"] == "complete"
    assert card["area_m2"] == 500.0
    assert card["base_type"] == "concrete"
    assert card["exploitable"] is False
    assert card["name"] == "Иван Петров"
    assert card["phone"] == "+79001234567"
    assert len(cards) == 1


def test_audio_path_stt_and_tts(tmp_path):
    """Аудиоканал: STT-заглушка даёт текст, ответ озвучен, пустое распознавание не рвёт звонок."""
    texts = {"a1.wav": "500 квадратных метров", "a2.wav": "бетон"}
    bridge, _ = make_bridge(tmp_path, stt_fn=lambda p: texts.get(p.split("/")[-1], ""))
    cid = bridge.start_call()["call_id"]

    r1 = bridge.handle_audio(cid, "a1.wav")
    assert r1["text"] == "500 квадратных метров"
    assert r1["state"] == "base"
    assert r1["audio_url"].startswith("fake://")
    assert r1["done"] is False

    r2 = bridge.handle_audio(cid, "a2.wav")
    assert r2["state"] == "exploitable"

    r3 = bridge.handle_audio(cid, "a3.wav")  # заглушка вернула "" -> тишина
    assert "error" in r3
    assert r3["done"] is False

    r4 = bridge.handle_utterance(cid, "нет")
    assert r4["state"] == "name"  # звонок жив после ошибки STT


def test_stt_error_call_survives(tmp_path):
    """Исключение STT -> error в результате, звонок продолжает работать."""

    def bad_stt(path):
        raise SttError("файл битый")

    bridge, _ = make_bridge(tmp_path, stt_fn=bad_stt)
    cid = bridge.start_call()["call_id"]
    r = bridge.handle_audio(cid, "x.wav")
    assert "ошибка распознавания речи" in r["error"]
    r2 = bridge.handle_utterance(cid, "500 квадратных метров")
    assert r2["state"] == "base"


def test_hangup_delivers_timeout_card(tmp_path):
    """Положил трубку без завершения -> карточка timeout; повторный end_call без дублей."""
    bridge, cards = make_bridge(tmp_path)
    cid = bridge.start_call()["call_id"]
    bridge.handle_utterance(cid, "500 квадратных метров")

    end = bridge.end_call(cid, reason="hangup")
    assert end["delivered"] is True
    assert end["status"] == "timeout"
    assert end["card"]["status"] == "timeout"
    assert end["card"]["area_m2"] == 500.0
    assert "base_type" in end["card"]["missing"]
    assert len(cards) == 1

    end2 = bridge.end_call(cid)
    assert end2["delivered"] is False
    assert end2["status"] == "already_delivered"
    assert len(cards) == 1


def test_max_turns_timeout(tmp_path):
    """Потолок MAX_TURNS: звонок закрывается карточкой timeout, не зависает."""
    settings = Settings(company_name="Тест-Ко", max_turns=3)
    bridge, cards = make_bridge(tmp_path, settings=settings)
    cid = bridge.start_call()["call_id"]

    result = None
    for _ in range(3):
        result = bridge.handle_utterance(cid, "бла бла")

    assert result["done"] is True
    assert result.get("timeout") is True
    assert result["card"]["status"] == "timeout"
    assert len(cards) == 1

    # после завершения реплики не перерабатываются
    r = bridge.handle_utterance(cid, "ещё раз")
    assert r["done"] is True
    assert r["card"] is None
    assert len(cards) == 1


def test_unknown_call_id_no_crash(tmp_path):
    """Неизвестный call_id во всех методах -> error/отказ, без исключений."""
    bridge, _ = make_bridge(tmp_path)
    r = bridge.handle_utterance("ghost", "привет")
    assert "error" in r and r["done"] is False
    r2 = bridge.handle_audio("ghost", "x.wav")
    assert "error" in r2
    r3 = bridge.end_call("ghost")
    assert r3["delivered"] is False
    assert r3["status"] == "unknown_call"


def test_two_calls_isolated(tmp_path):
    """Два параллельных звонка не смешивают сессии; карточки независимы."""
    bridge, cards = make_bridge(tmp_path)
    a = bridge.start_call()["call_id"]
    b = bridge.start_call()["call_id"]

    bridge.handle_utterance(a, "500 квадратных метров")
    bridge.handle_utterance(a, "бетон")  # a -> exploitable
    rb = bridge.handle_utterance(b, "800 квадратных метров")
    assert rb["state"] == "base"  # b не тронут репликами звонка a

    result = None
    for line in ["профлист"] + SCRIPT[2:]:
        result = bridge.handle_utterance(b, line)
    assert result["done"] is True
    assert result["card"]["status"] == "complete"
    assert result["card"]["area_m2"] == 800.0
    assert result["card"]["base_type"] == "profiled"

    end = bridge.end_call(a)  # a брошен на exploitable
    assert end["status"] == "timeout"
    assert len(cards) == 2


def test_on_card_exception_swallowed(tmp_path):
    """Сбой доставки карточки (CRM) не роняет звонок: диалог завершается штатно."""

    def bad_card(card):
        raise RuntimeError("CRM недоступна")

    bridge = TelephonyBridge(
        settings=Settings(company_name="Тест-Ко"),
        llm=StubLLM(),
        stt_fn=lambda path: "",
        tts_fn=lambda text, cid: None,
        on_card=bad_card,
        audio_dir=str(tmp_path / "audio"),
    )
    cid = bridge.start_call()["call_id"]
    result = None
    for line in SCRIPT:
        result = bridge.handle_utterance(cid, line)

    assert result["done"] is True
    assert result["card"]["status"] == "complete"