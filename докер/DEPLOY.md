# DEPLOY.md — развёртывание в Docker

Инструкция для машины, где работает Docker демон. Код приложения при переносе **не меняется**:
все пути настраиваются через переменные окружения (`DATA_DIR`, `HF_HOME`), в коде нет захардкоженных
системных путей.

## Перенос проекта на сервер

Контекст сборки — корень проекта, поэтому переносится **вся папка `ai-call-admin/`**
(без `.venv`, кэшей, данных и секретов):

```bash
# На рабочей машине (WSL), из ~/qwencode:
tar czf ai-call-admin.tar.gz \
  --exclude='__pycache__' --exclude='.pytest_cache' \
  --exclude='out' --exclude='models' --exclude='.env' \
  -C /home/rafael/qwencode ai-call-admin
# → архив ~/ai-call-admin.tar.gz (~1 МБ); scp/флешка на сервер
```

```bash
# На сервере:
tar xzf ai-call-admin.tar.gz
cd ai-call-admin
mkdir -p out                 # карточки лидов; должен принадлежать uid 1000
                             # (обычный первый пользователь сервера — им и есть)
cd докер
cp .env.example .env         # секреты НЕ переносим архивом — заполнить на месте
docker compose up -d --build # первая сборка 3-5 минут
curl localhost:8010/health
```

`models/` (модель Silero, 62 МБ) в архив не включена: в образе Docker нет torch, TTS в
контейнере и так отключён (см. «Известные ограничения»). `out/` тоже не переносим —
деловые карточки лидов на сервер появляются с первого реального звонка/обращения.

## Состав папки `докер/`

| Файл | Назначение |
|---|---|
| `Dockerfile` | образ `python:3.12-slim`, non-root uid 1000, HEALTHCHECK |
| `docker-compose.yml` | один сервис, порт 8010, volumes для данных и кэша модели |
| `.env.example` | шаблон настроек (22 переменные), скопировать в `.env` рядом |
| `DEPLOY.md` | этот файл |
| `README_DEPLOY.txt` | краткая памятка на одну страницу |

## Требования к хосту

- Docker Engine 20.10+ и плагин `docker compose` v2 (`docker compose version`).
- Свободный порт **8010** (или поменяйте в `docker-compose.yml`).
- ~2 ГБ на образ и ~500 МБ на модель Whisper в volume.
- Выход в интернет при **первом** запуска распознавания — скачается модель; дальше берётся из volume.

## Быстрый старт

```bash
cd докер
cp .env.example .env          # при необходимости поправьте COMPANY_NAME, LLM_PROVIDER
docker compose up -d --build  # первая сборка 3-5 минут
curl localhost:8010/health
```

Ожидаемый ответ:

```json
{"ok":true,"llm":"stub","stt":true,"tts":false}
```

`stt: true` — распознавание речи работает; `llm` — текущий провайдер (`stub` без локальной LLM — это нормально).

## Проверка после запуска

```bash
# 1. Создать сессию
SID=$(curl -s -X POST localhost:8010/api/session | python3 -c "import sys,json;print(json.load(sys.stdin)['session_id'])")

# 2. Отправить тестовое аудио (файлы лежат в tests/fixtures/ проекта)
curl -s -X POST localhost:8010/api/audio \
  -F "session_id=$SID" \
  -F "file=@../tests/fixtures/lead_0.wav;type=audio/wav"

# 3. Убедиться, что карточка сохранилась
curl -s "localhost:8010/api/leads?limit=1"
ls ../out/            # leads.csv, leads.jsonl, uploads/
```

## Что где лежит

| На хосте | В контейнере | Contents |
|---|---|---|
| `../out/` | `/data` | `leads.csv`, `leads.jsonl`, `uploads/` (загруженное аудио) |
| volume `whisper-cache` | `/models/hf` | кэш модели faster-whisper |

Права: контейнер работает под uid/gid **1000** — тем же, что обычный пользователь Linux.
Файлы в `../out/` остаются вашими, «permission denied» при записи карточек не будет.

## Полезные команды

```bash
docker compose logs -f          # логи приложения
docker compose restart          # перезапуск
docker compose down             # остановить (данные в ../out сохранятся)
docker compose down -v          # остановить и удалить volume с кэшем модели
docker exec ai-call-admin python -m pytest   # тестов внутри образа нет — см. ниже
```

## Настройка LLM

По умолчанию `LLM_PROVIDER=stub` — бот работает по жёсткому сценарию без внешней модели.
Варианты в `.env`:

- `LLM_PROVIDER=ollama` + `OLLAMA_BASE_URL` — локальный Qwen. Если Ollama запущен **на хосте**,
  из контейнера он недоступен по `localhost`: укажите `host.docker.internal`
  (на Linux добавьте `extra_hosts: - "host.docker.internal:host-gateway"` в сервис).
- `LLM_PROVIDER=gigachat` + `GIGACHAT_CLIENT_ID`/`GIGACHAT_CLIENT_SECRET` — облачный GigaChat.
- `LLM_PROVIDER=auto` — попробовать Ollama, затем GigaChat, иначе stub.

Telegram опционален: задайте `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID` — карточки будут
дублироваться в чат, помимо файлов.

## Известные ограничения

- В образе нет torch/Silero: голосовой **ответ** (TTS) отключён, `audio_url` будет `null`.
  Распознавание входящего аудио (STT) работает.
- Телефония не подключена (по условию MVP): аудио подаётся файлом через `/api/audio`.
- Модель Whisper скачивается при первом обращении — первый запрос может занять ~30 секунд.