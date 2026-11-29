# Isolated browser container (security part 4): Chromium + the launcher, nothing else.
# Base pinned to the Playwright version in uv.lock (1.65.2); digest pinned in docker-compose.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble
COPY app/browser_launcher/main.py /opt/launcher/launcher.py
ENV HOME=/tmp \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LAUNCHER_PORT=9300 \
    BROWSER_TMP=/tmp
USER pwuser
EXPOSE 9300
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9300/healthz', timeout=3)"
CMD ["python", "/opt/launcher/launcher.py"]
