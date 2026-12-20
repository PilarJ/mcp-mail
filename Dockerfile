# Rollback = restore the whole Dockerfile, not only this FROM line (see README, Rollback).
FROM python:3.15-alpine

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

# pip is removed on purpose: the runtime never needs it, and the setuptools copy
# vendored inside pip carries CVE-2025-47273 (HIGH).
RUN pip install --no-cache-dir . && pip uninstall -y pip

# Run as an unprivileged user. /data must exist and be owned by it before the
# VOLUME line so fresh named volumes inherit that ownership. The group gets an
# explicit GID: a --system user would otherwise get one from the system range.
RUN addgroup -S -g 10001 app \
    && adduser -S -u 10001 -G app -H -s /sbin/nologin app \
    && mkdir -p /data/fastmcp \
    && chown -R app:app /data

# Audit log of sent mail; mount a volume so it survives container replacement.
VOLUME ["/data"]
ENV DATA_DIR=/data

# FastMCP keeps OAuth client registrations and the tokens it issued under its
# home directory, which defaults to somewhere inside the container. Left there,
# every rebuild silently signs every connector out. Point it at the volume.
ENV FASTMCP_HOME=/data/fastmcp

EXPOSE 8000

USER app

# The deployed commit, reported as the Sentry release:
# docker build --build-arg GIT_SHA="$(git rev-parse HEAD)" ...
# Declared last so a new commit does not invalidate the layers above.
ARG GIT_SHA=""
ENV SENTRY_RELEASE=$GIT_SHA

CMD ["mail-mcp"]
