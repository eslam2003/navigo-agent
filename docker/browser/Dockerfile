# Isolated browser container (security part 4): Chromium + the launcher, nothing else.
# Base pinned to the Playwright version in uv.lock (1.65.2) and by digest.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble@sha256:38dd67fc654b56b3cba611e4c8eb71cd33750e1cd29eea2a5dc00b484817a75f
# The image ships Chromium (/ms-playwright) but no longer the Python package: install it with
# the exact versions and hashes from uv.lock (docker/browser/requirements.txt).
COPY docker/browser/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes --break-system-packages -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt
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
