# Multi-stage Dockerfile for ThesisForge
FROM python:3.12-slim AS builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md ./

RUN uv export --no-dev --no-hashes --output-file requirements.txt \
    && uv pip install --system --no-cache-dir -r requirements.txt \
    && rm requirements.txt

# gui/ and assets/ are wheel inputs: hatchling force-includes them into the package.
COPY src ./src
COPY gui ./gui
COPY assets ./assets

RUN uv pip install --system --no-cache-dir --no-deps .

# Production Runner Stage
FROM python:3.12-slim AS runner

WORKDIR /app

# Security: Create non-root user and home directory
RUN groupadd -r thesisforge && useradd -r -m -g thesisforge thesisforge

COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin/thesisforge /usr/local/bin/thesisforge
COPY --from=builder /usr/local/bin/uvicorn /usr/local/bin/uvicorn

COPY config.yaml.example ./config.yaml
COPY gui ./gui
COPY assets ./assets

RUN mkdir -p /app/data /home/thesisforge/.thesisforge \
    && chown -R thesisforge:thesisforge /app /home/thesisforge


USER thesisforge

ENV THESISFORGE_PORT=8000
ENV THESISFORGE_HOST=0.0.0.0
ENV THESISFORGE_ENVIRONMENT=production

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

CMD ["thesisforge", "run", "--host", "0.0.0.0", "--port", "8000"]
