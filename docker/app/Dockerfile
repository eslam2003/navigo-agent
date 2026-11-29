# NaviGo application image: bot, worker, beat, API, migrations and mock_site (Phase 8).
# No browser inside: Chromium runs only in the isolated browser container (BROWSER_LAUNCHER_URL).
# Base images are pinned by digest (update both tag and digest together).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=ghcr.io/astral-sh/uv:0.10.2@sha256:94a23af2d50e97b87b522d3cea24aaf8a1faedec1344c952767434f69585cbf9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    HOME=/tmp PYTHONPATH=/app
WORKDIR /app
# Playwright's bundled Node driver (used only to attach to the launcher over CDP) needs libatomic.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY mock_site ./mock_site
COPY scripts ./scripts
COPY security ./security
COPY migrations ./migrations
COPY alembic.ini ./
# storage_states is a volume in compose; creating it here gives the volume the right owner.
RUN useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin navigo \
    && mkdir -p /app/storage_states && chown navigo /app/storage_states && chmod 700 /app/storage_states
USER navigo
CMD ["python", "-c", "print('choose a command')"]
