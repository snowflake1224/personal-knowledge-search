FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HOME=/tmp HF_HOME=/app/data/models/huggingface
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml .
COPY alembic.ini .
COPY app app
COPY db db
RUN pip install --no-cache-dir .
RUN mkdir -p /app/data/blobs /app/data/models && chown -R 65532:65532 /app
USER 65532
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
