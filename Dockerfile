FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    XMAIL_DATA_DIR=/data \
    XMAIL_HOST=0.0.0.0 \
    XMAIL_PORT=8790

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

RUN groupadd --system --gid 10001 xmail \
    && useradd --system --uid 10001 --gid xmail --home-dir /app --shell /usr/sbin/nologin xmail \
    && mkdir -p /data \
    && chown xmail:xmail /data

COPY --chown=xmail:xmail app.py ./
COPY --chown=xmail:xmail xmail ./xmail

USER xmail
VOLUME ["/data"]
EXPOSE 8790

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8790/api/health', timeout=3).status == 200 else 1)"]

CMD ["python", "app.py"]
