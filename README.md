# AI-администратор входящих звонков (MVP)

Локальный прототип бота, который принимает входящие обращения в текстовом или голосовом виде,
собирает параметры заявки и сохраняет карточку лида. Ниша: кровельные материалы, B2B.

Бот **не консультирует** по толщине, смете и монтажу — только квалифицирует лид и передаёт менеджеру.

## Что умеет

- Сценарий из 5 шагов: площадь (м²) → тип основания → эксплуатируемая кровля → имя → телефон → подтверждение.
- Распознавание речи локально через faster-whisper (CPU, без облака).
- Извлечение параметров regex-ом; LLM только как запасной вариант (не источник цифр).
- Защита от выхода из сценария: техвопросы → «это к менеджеру», 2 неудачные попытки на слот → частичная карточка.
- Карточки лидов пишутся в `out/leads.jsonl` и `out/leads.csv` (Telegram опционален).
- Веб-страница для ручного теста: текст и загрузка аудио.

## Быстрый старт (локально)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

cp .env.example .env          # при необходимости поправьте COMPANY_NAME, LLM_PROVIDER
python -m app.main            # http://localhost:8010
```

Откройте `http://localhost:8010`, нажмите «Новая сессия» и ведите диалог текстом или загрузите аудио.

Первый запуск распознавания скачивает модель Whisper (~150 МБ для `base`) в кэш HuggingFace.

## Переменные окружения

Полный список с комментариями — в `.env.example`. Ключевые:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `COMPANY_NAME` | `Кровля-Опт` | Название в приветствии |
| `LLM_PROVIDER` | `stub` | `auto` \| `ollama` \| `gigachat` \| `stub` |
| `OLLAMA_BASE_URL` / `OLLAMA_MODEL` | `http://localhost:11434` / `qwen2.5:7b` | Локальный LLM |
| `WHISPER_MODEL` | `large-v3-turbo` | `tiny` \| `base` \| `small` \| `medium` \| `large-v3` \| `large-v3-turbo` |
| `MAX_TURNS` / `MAX_SLOT_RETRIES` | `14` / `2` | Лимиты диалога (после 2 промахов слот уходит в `missing`, диалог продолжается) |
| `SESSION_TTL_SEC` | `900` | Время жизни сессии бездействия |
| `DATA_DIR` | `<проект>/out` | Куда писать карточки и загрузки |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | пусто | Если заданы — карточка дублируется в Telegram |
| `TTS_MODEL_PATH` | `<проект>/models/v3_7ru.pt` | Путь к .pt-модели Silero; если файла нет — fallback на edge-tts |
| `TTS_VOICE` | `aidar` | Голос Silero: `aidar` \| `baya` \| `eugene` \| `kseniya` \| `xenia` |

**Выбор whisper-модели под задачу:**
- `small` — **для живого демо**: распознавание фразы ~2–4 с на CPU (в `.env` проекта включена именно она);
- `large-v3-turbo` — **для офлайн-проверки точности**: ~7–14 с на фразу, максимум качества;
- `medium` — компромисс, если `small` не хватает точности на конкретных фразах.

## Демо-режимы (DEMO_MODE)

Переменная `DEMO_MODE` в `.env` (по умолчанию `live` — текущее поведение):

- **`live`** — реальные STT/TTS: Whisper распознаёт микрофон, Silero озвучивает ответы
  (шаблонные фразы из кэша, ~1.6–2.5 с на шаг).
- **`scripted`** — сценарный режим для записи демо-видео и презентаций:
  - `/api/audio` **не вызывает Whisper**: на любую реплику клиента (или просто нажатие
    «Говорить/Стоп») выполняется следующий шаг сценария — площадь 500 → бетон →
    не эксплуатируемая → Иван Петров → телефон → «да»;
  - шаги берутся из состояния сессии: после перезагрузки страницы сценарий начинается заново,
    несколько вкладок не сбивают друг друга;
  - ответ бота отдаётся **мгновенно** из TTS-кэша: при старте предсинтезируются все фразы
    сценария, включая динамическое «Итого: …»;
  - в лог пишется `demo_mode=scripted, step=N, stt_ms=0, tts_ms=0`;
  - сценарий редактируется без переписывания кода — список `CLIENT_STEPS` в `app/demo_script.py`;
  - карточки лидов из scripted-режима тоже пишутся в `out/leads.jsonl` (после демо удалите тестовые записи).

Включить: `DEMO_MODE=scripted` в `.env` и перезапустить сервер. В scripted-режиме страница
демо не озвучивает филлер ожидания (ответ мгновенный) и не отбраковывает короткую запись.

`LLM_PROVIDER=auto` пробует Ollama, затем GigaChat (если есть ключ), иначе падает обратно на `stub` —
приложение запускается без каких бы то ни было ключей.

## Эндпоинты

| Метод | Путь | Описание |
|---|---|---|
| GET | `/health` | `{"ok":true,"llm":"stub","stt":true,"tts":false}` |
| GET | `/` | Веб-страница demo |
| POST | `/api/session` | Создать сессию → `{"session_id","greeting"}` |
| POST | `/api/chat` | Текст: `{"session_id","text"}` → `{"reply","state","card","done"}` |
| POST | `/api/audio` | multipart: `session_id`, `file` → `{"text","reply","state","card","done","audio_url"}` |
| GET | `/api/leads?limit=50` | Последние карточки из `leads.jsonl` (без transcript) |
| GET | `/api/stats` | Миниметрика: статусы, дни, % закрытых, callback/без-телефона |
| GET | `/stats` | HTML-отчёт метрик |
| GET | `/files/...` | Загруженные аудио и синтезированные wav |

Пример текстового диалога:

```bash
SID=$(curl -s -X POST localhost:8010/api/session | python3 -c "import sys,json;print(json.load(sys.stdin)['session_id'])")
for M in "120 м2" "бетон" "нет" "Иван" "8 900 123-45-67" "да"; do
  curl -s -X POST localhost:8010/api/chat -H 'Content-Type: application/json' \
    -d "{\"session_id\":\"$SID\",\"text\":\"$M\"}"
done
```

## Тесты

```bash
pip install -r requirements-dev.txt
pytest tests/ -q
```

- `tests/test_dialog.py` — 5 тестов машины состояний на Stub-LLM (без сети): полный диалог,
  офф-топик, лимит повторов, правка данных на подтверждении, детект инъекции.
- `tests/test_audio.py` — интеграционный: 6 wav-файлов (`tests/fixtures/`) проходят через
  `/api/audio` end-to-end и дают карточку `status=complete`. Требует установленного
  faster-whisper и первой загрузки модели.

## Docker

Файлы развёртывания лежат в `докер/` (подробности — `докер/DEPLOY.md`).

```bash
cd докер
cp .env.example .env      # необязательно: без файла работают дефолты
docker compose up -d --build
curl localhost:8010/health
```

- Порт: `8010`.
- `../out` монтируется в `/data` — карточки и загрузки сохраняются на хосте.
- Отдельный volume `whisper-cache` → `/models/hf`: модель не скачивается заново при пересоздании контейнера.
- В образе нет torch/Silero и нет телефонии — только текст, STT и сохранение лидов.
- Контейнер работает под non-root пользователем с uid/gid 1000 — совпадает с обычным пользователем хоста.

Проверка аудио в контейнере:

```bash
curl -s -X POST localhost:8010/api/session          # взять session_id
curl -s -X POST localhost:8010/api/audio \
  -F "session_id=<SID>" -F "file=@tests/fixtures/lead_0.wav;type=audio/wav"
```

## Структура

```
app/
  config.py    настройки из .env + лимиты (CRM, RETENTION_DAYS, DEMO_MODE)
  dialog.py    машина состояний, regex-извлечение слотов, карточка лида, transfer
  demo_script.py  сценарий DEMO_MODE=scripted (запись демо-видео)
  llm.py       адаптеры Stub / Ollama / GigaChat + фабрика get_llm()
  stt.py       faster-whisper (ленивая загрузка, опциональный пакет)
  tts.py       Silero TTS (опциональный: без torch/модели -> edge-tts -> None)
  notify.py    карточки в leads.jsonl + leads.csv; Telegram/Bitrix24/webhook опц.
  stats.py     агрегация метрик для /api/stats
  cleanup.py   автоочистка старых аудио по RETENTION_DAYS (152-ФЗ)
  telephony.py мост телефонии: звонок -> сессия бота -> карточка (SIP-адаптер — шаг 7)
  main.py      FastAPI: /api/session, /api/chat, /api/audio, /api/leads, /api/stats, /health
  static/index.html   страница демо (без внешних CDN)
  static/stats.html   HTML-отчёт метрик
tests/
  12 файлов: dialog, audio, phone, area_words, stt_tts, demo_script, telephony,
  transfer_callback, crm, stats, cleanup, recording_notice
  fixtures/       6 тестовых wav (озвучены голосом Microsoft Irina, ru)
```

## Известные ограничения

- Аудио принимаются файлом и микрофоном браузера (живая запись работает);
  телефония (SIP-адаптер к АТС) не подключена — шаг 7 ROADMAP.
- TTS: по умолчанию локальный Silero (`models/v3_7ru.pt`, torch ставится через `requirements-tts.txt`);
  если torch/модели нет — сетевой fallback edge-tts (нужен интернет); если и его нет — `audio_url=null`.
- **Лицензия Silero (критично для продажи):** модели v3/v4/v5 TTS — некоммерческие
  (CC-BY-NC-SA; MIT только у `v5_cis_base*` — CIS-языки, не русский). Демо и
  пилоты — бесплатно; для коммерческого продукта TTS заменяется на Yandex
  SpeechKit (~0,1626 ₽/15 сек распознавания, ~0,25 ₽/блок синтеза до 250 символов)
  или Сбер SaluteSpeech — статья расходов клиента (в подписке или отдельно).
- `RETENTION_DAYS=180` (по умолчанию): старые аудиофайлы в `uploads/` и `tts/`
  автоудаляются при старте сервера (152-ФЗ: рекомендованный срок хранения аудио
  ≤ 6 месяцев, см. `LEGAL_152-FZ.md`); `leads.jsonl`/`leads.csv` не удаляются
  никогда. 0 — отключено.
- `av` зафиксирован на `18.1.1`: версия 19.x ломает `faster-whisper.decode_audio`.
- Распознавание телефонного номера чувствительно к тому, как номер произнесён: цифры лучше называть по одной.