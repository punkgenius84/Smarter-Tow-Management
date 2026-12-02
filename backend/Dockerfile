# syntax=docker/dockerfile:1.7
# Smarter Tow Management API: one image for the web process and the migration job.
#
#   web:        (default CMD) uvicorn on :8000
#   preflight:  python -m app.config_check
#   migrate:    alembic upgrade head        (MIGRATION_DATABASE_URL = migrator role)
#   grants:     python -m app.db_roles grant && python -m app.db_roles check
#
# Provider-independent (issue #57; docs/DEPLOYMENT.md). Pin the base image by digest in the
# registry the owner chooses; the tag below is the reviewed starting point.
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /build
# Hash-locked: the build fails if any downloaded artifact doesn't match requirements.lock.
COPY requirements.lock ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock

FROM ${PYTHON_IMAGE} AS runtime
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/srv \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production
# Unprivileged, fixed IDs so orchestrators can enforce runAsNonRoot / runAsUser.
RUN groupadd --system --gid 10001 stm \
 && useradd --system --uid 10001 --gid stm --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin stm
COPY --from=build /opt/venv /opt/venv
WORKDIR /srv
COPY --chown=root:root alembic.ini ./
COPY --chown=root:root migrations ./migrations
COPY --chown=root:root app ./app
# Code is root-owned and read-only to the app user; nothing is written at runtime.
USER 10001:10001
EXPOSE 8000
# No HEALTHCHECK: the orchestrator probes /api/v1/health (liveness) and /api/v1/ready
# (readiness) as described in docs/OPERATIONS.md.
# --no-access-log: the app writes its own access log without query strings.
# Proxy headers are trusted only from FORWARDED_ALLOW_IPS (uvicorn default: 127.0.0.1);
# set it to the load balancer's address range in the deployment, never "*".
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--no-access-log", "--no-server-header"]
