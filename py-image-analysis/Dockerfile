# ─── builder stage: wheels compiled here, never shipped ──────────────────────
# The dependencies are a scientific stack (numpy, pillow, matplotlib) and the
# pipeline builds for --platform linux/arm64 on an amd64 agent, so anything that
# falls back to compiling does so under emulation. Keeping the compiler in a
# throwaway stage means the runtime image carries the result, not the toolchain.
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

# A venv rather than the system site-packages: it is one directory to copy into
# the runtime stage, and it cannot pick up anything the base image happens to ship.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# ─── runtime stage ───────────────────────────────────────────────────────────
FROM python:3.12-slim

# APP_ENV is supplied by the pipeline (fastapiPublishDockerImageGraviton passes
# --build-arg APP_ENV=stage|prod, derived from BUILD_ENV). Nothing reads it yet:
# it is baked in so a running container can say which environment it was built
# for, and so the arg buildx always passes is declared rather than warned about.
ARG APP_ENV=stage
ENV APP_ENV=${APP_ENV}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Kolkata \
    PATH="/opt/venv/bin:$PATH"

# tini: uvicorn is PID 1 otherwise, and PID 1 does not get default signal
# handlers — an ECS SIGTERM would be ignored until the 30s kill timer.
# tzdata: without it TZ above is silently ignored and every timestamp is UTC.
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --system appgroup && useradd --system --gid appgroup appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

COPY app ./app
# The numbered schema steps the API applies at start-up (app/core/migrations.py
# reads /app/migrations/record). Without them the process refuses to start.
COPY migrations ./migrations
# postgres_init.sql and the provisioning scripts, so a container can create or
# migrate its own schema without a second image.
COPY scripts ./scripts

RUN chown -R appuser:appgroup /app

USER appuser

# 8000, matching app_port in app/config.py. The ECS task definition and the ALB
# target group must name the same number.
ENV APP_PORT=8000
EXPOSE 8000

ENTRYPOINT ["/usr/bin/tini", "--"]
# sh -c so APP_PORT is expanded, `exec` so uvicorn replaces the shell and still
# receives SIGTERM directly from tini. Open requests get 5 s before the
# lifespan shutdown starts its 20 s queue drain (DRAIN_S in
# app/core/queue_worker.py), so the whole stop fits ECS's 30 s stopTimeout.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${APP_PORT} --timeout-graceful-shutdown 5"]
