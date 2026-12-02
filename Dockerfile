FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    ENABLE_POLLER=true \
    DATABASE_PATH=/data/delays.db \
    PORT=8000

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app app
COPY templates templates
COPY static static

COPY entrypoint.sh /entrypoint.sh
RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data \
    && chmod +x /entrypoint.sh
# Starts as root only long enough to fix volume ownership, then runs as appuser.

# Keep history across restarts by mounting a volume here.
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://localhost:%s/healthz' % os.environ['PORT'])" || exit 1

# entrypoint.sh runs gunicorn with ONE worker on purpose: the background poller
# must run exactly once.
CMD ["/entrypoint.sh"]
