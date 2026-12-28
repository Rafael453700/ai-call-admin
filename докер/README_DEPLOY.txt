РАЗВЁРТЫВАНИЕ В DOCKER — КРАТКАЯ ПАМЯТКА
=========================================

Папка докер/ содержит всё для запуска приложения в контейнере.
Код приложения менять не нужно: пути настраиваются через DATA_DIR и HF_HOME.

ФАЙЛЫ
  Dockerfile          образ python:3.12-slim, пользователь uid/gid 1000
  docker-compose.yml  сервис ai-call-admin, порт 8010
  .env.example        шаблон настроек (22 переменные)
  DEPLOY.md           полная инструкция

ЗАПУСК (3 команды)
  cd докер
  cp .env.example .env
  docker compose up -d --build

ПРОВЕРКА
  curl localhost:8010/health
  -> {"ok":true,"llm":"stub","stt":true,"tts":false}

ГДЕ ЛИДЫ
  На хосте:  ../out/leads.csv и ../out/leads.jsonl
  В них же:  ../out/uploads/ — загруженное аудио
  Через API: curl "localhost:8010/api/leads?limit=10"

ДАННЫЕ И КУШ
  ../out            -> /data        карточки и загрузки (остаются на хосте)
  whisper-cache     -> /models/hf   кэш модели Whisper (volume, не перекачивается)

ПРАВА ДОСТУПА
  Контейнер работает под uid/gid 1000 — тем же, что обычный пользователь Linux.
  Файлы в ../out принадлежат вам, запись карточек не блокируется.

ПОРТ
  8010. Если занят — поменяйте "8010:8010" в docker-compose.yml.

ОСТАНОВКА
  docker compose down        (данные сохраняются)
  docker compose down -v     (плюс удалить кэш модели)

ЧЕГО НЕТ В ОБРАЗЕ
  torch / Silero TTS  — голосовой ответ отключён, audio_url = null
  телефония           — аудио подаётся файлом через /api/audio
  тесты pytest        — гоняются на хосте: pytest tests/

ПОДРОБНЕЕ
  см. DEPLOY.md в этой же папке и README.md в корне проекта