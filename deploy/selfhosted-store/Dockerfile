FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir "aiohttp>=3.10,<4"

COPY tools/unifideck-store/catalog.py /app/catalog.py
COPY tools/unifideck-store/ui.py /app/ui.py
COPY tools/unifideck-store/server.py /app/server.py

ENV STORE_DATA_DIR=/data/games \
    STORE_HOST=0.0.0.0 \
    STORE_PORT=9880 \
    STORE_NAME="Self-Hosted Store" \
    PYTHONUNBUFFERED=1

EXPOSE 9880

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9880/healthz', timeout=3)"

CMD ["python3", "/app/server.py"]
