# AI-администратор входящих звонков — MVP
# Базовый образ: python:3.12-slim (все бинарные зависимости имеют-manylinux колёса, сборка из исходников не нужна)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/models/hf

WORKDIR /app

# Зависимости ставим отдельным слоем, чтобы не перекачивать их при правках кода
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# Карточки лидов, загрузки, кэш whisper-модели — всё в volumes (/data, /models)
# uid/gid 1000 = обычный пользователь хоста: смонтированный ./out не будет "permission denied"
RUN mkdir -p /data/uploads /models/hf \
    && useradd --create-home --uid 1000 --gid 1000 appuser \
    && chown -R 1000:1000 /app /data /models
USER 1000:1000

EXPOSE 8010

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8010/health',timeout=4)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010"]