# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ENV=prod \
    DATA_DIR=/data \
    SCREENER_DATA_DIR=/data \
    SEED_FUNDS_PATH=/app/data/ETF_Index_Shortlist.xlsx

WORKDIR /app
COPY requirements-web.txt constraints-web.txt ./
RUN pip install -r requirements-web.txt -c constraints-web.txt

COPY screener ./screener
COPY web ./web
COPY data/ETF_Index_Shortlist.xlsx ./data/ETF_Index_Shortlist.xlsx

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data && chown app:app /data
USER 10001

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --start-interval=2s --retries=3 \
  CMD python -c "import os,sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT', '8000'), timeout=4).status == 200 else 1)"

# PORT is set by Render; on EC2/compose it is unset and the app listens on 8000.
# `exec` keeps uvicorn as PID 1 so it receives SIGTERM directly.
CMD ["sh", "-c", "exec uvicorn web.server:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*' --ws-ping-interval 20 --ws-ping-timeout 20 --ws-max-size 4096"]
