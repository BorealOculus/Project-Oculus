# PostgreSQL 18 + pgvector on the official postgres image (Debian 13), patched at build time.
# Replaces pgvector/pgvector:pg18, which is built on Debian 12 with ~100 known HIGH/CRITICAL CVEs.
# The official image already has the PostgreSQL (PGDG) apt repository configured.
FROM postgres:18

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-18-pgvector \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
