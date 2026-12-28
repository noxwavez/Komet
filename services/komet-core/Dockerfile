# komet-core: the hub's gateway (port 3090) in one small Python service.
FROM python:3.12.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 KOMET_REPO_DIR=/komet \
    KOMET_CONFIG_DIR=/komet/config KOMET_DATA_DIR=/data
WORKDIR /komet/services/komet-core
COPY services/komet-core/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY config /komet/config
COPY services/komet-core/komet ./komet
RUN useradd --uid 10003 --create-home komet && mkdir -p /data && chown komet /data
USER 10003
# 3091 is the hub's remote door: nothing listens on it unless remote access is on (komet/main.py), and nothing publishes it but the remote overlay.
EXPOSE 3090 3091
HEALTHCHECK --interval=20s --timeout=5s --start-period=15s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:3090/health')"
CMD ["python", "-m", "komet.main"]
