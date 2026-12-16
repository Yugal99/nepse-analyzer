FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Asia/Kathmandu
WORKDIR /app

COPY pyproject.toml ./
COPY app ./app
RUN pip install --upgrade pip && pip install .

COPY alembic.ini ./
COPY alembic ./alembic
COPY scripts ./scripts

RUN useradd --create-home --uid 1000 nepse && mkdir -p /app/data && chown -R nepse /app/data
USER nepse

# Migrations run on start; command picks web vs worker (see docker-compose.yml)
ENTRYPOINT ["sh", "-c", "alembic upgrade head && exec \"$@\"", "--"]
CMD ["uvicorn", "app.web.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
