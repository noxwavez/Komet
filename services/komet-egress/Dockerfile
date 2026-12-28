# komet-egress: the agent engine's one way out to the internet, used only when the owner has switched the internet
# on (compose/docker-compose.hub.internet.yml). One file on Python's standard library: nothing is installed.
FROM python:3.12.12-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
COPY --chown=root:root --chmod=0555 services/komet-egress/proxy.py /srv/proxy.py
# Its own account: this service shares no folder with any other.
RUN useradd --uid 10005 --no-create-home komet-egress
USER 10005
EXPOSE 3128
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import socket;socket.create_connection(('127.0.0.1',3128),3).close()"
CMD ["python", "/srv/proxy.py"]
