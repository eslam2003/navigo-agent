# NaviGo application image (mock_site now; bot, worker, beat and API in Phase 8).
# No browser inside: Chromium runs only in the isolated browser container.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.10.2 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY mock_site ./mock_site
COPY scripts ./scripts
COPY security ./security
RUN useradd --system --uid 10001 --home-dir /nonexistent --shell /usr/sbin/nologin navigo
USER navigo
CMD ["python", "-c", "print('choose a command')"]
