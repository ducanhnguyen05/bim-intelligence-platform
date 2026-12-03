# Django API (gunicorn), ingestion worker, migrations and demo seeding all use this image.
# Build context: the repository root (see deploy/compose.yaml and /.dockerignore).
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# An unprivileged user owns nothing but the two data directories.
RUN groupadd --system --gid 10001 bim \
 && useradd --system --uid 10001 --gid bim --home-dir /app --no-create-home --shell /usr/sbin/nologin bim

WORKDIR /app
# Dependencies first (cached between code changes); every package is hash-checked.
COPY backend/requirements.txt ./requirements.txt
RUN pip install --require-hashes -r requirements.txt

COPY backend/ ./
# Named volumes mounted here start with this ownership (Docker copies it on first use).
RUN mkdir -p /data/storage /srv/static \
 && chown bim:bim /data/storage /srv/static \
 && python -m compileall -q /app

USER bim
# The root filesystem is read-only at run time (compose.yaml); HOME points at the /tmp tmpfs.
ENV BIM_ENV=prod \
    HOME=/tmp \
    STORAGE_ROOT=/data/storage \
    STATIC_ROOT=/srv/static
EXPOSE 8000

# The API by default; compose.yaml overrides the command for the worker, migrations and seeding.
CMD ["gunicorn", "config.wsgi:application", "--config", "python:config.gunicorn"]
