FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends -y git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app app

COPY pyproject.toml README.md ./
COPY src ./src
COPY scripts/prepare_retrieval_models.py scripts/evaluate_retrieval.py ./scripts/
COPY evaluation/cases.json ./evaluation/cases.json
COPY evaluation/issues ./evaluation/issues
ARG INSTALL_HYBRID=false
RUN python -m pip install --no-cache-dir ".[web]" \
    && if [ "$INSTALL_HYBRID" = "true" ]; then \
         python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch==2.7.1+cpu' \
         && python -m pip install --no-cache-dir '.[hybrid]'; \
       fi \
    && mkdir -p /data/snapshots /data/indexes /data/models /data/results /data/logs /data/db \
    && chown -R app:app /app /data

USER app
HEALTHCHECK --interval=20s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3)" || exit 1

CMD ["python", "-m", "repoevidence.api.container_main"]
