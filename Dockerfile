# Python 3.12: 3.10 reached end of life (Oct 2026, no more security fixes), and patched Pillow needs >= 3.11.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HEARTBEAT_FILE=/tmp/oracle-heartbeat

WORKDIR /app

# Security patches for the OS layer (OpenSSL, apt, zstd, ...) and pip's own build tools.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir --upgrade pip setuptools wheel "jaraco.context>=6.1.0"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip uninstall -y setuptools wheel   # build-only tools, not needed at runtime (and a CVE surface)

# Bake the local embedding model into the image (one-time ~64 MB download at build).
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/app/data/models')"

COPY . .

RUN useradd --create-home --uid 1000 oracle \
    && mkdir -p /app/data/images /app/logs \
    && chown -R oracle:oracle /app
USER oracle

# Healthy = the bot wrote a heartbeat in the last 3 minutes (it only does while connected to Discord).
HEALTHCHECK --interval=60s --timeout=5s --start-period=120s --retries=3 \
    CMD python -c "import os,sys,time; p=os.environ['HEARTBEAT_FILE']; sys.exit(0 if os.path.exists(p) and time.time()-os.path.getmtime(p) < 180 else 1)"

CMD ["python", "bot.py"]
