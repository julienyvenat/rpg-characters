FROM python:3.10-slim AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /build
COPY pyproject.toml README.md ./
COPY rpg_characters ./rpg_characters
RUN pip wheel --wheel-dir /wheels .

FROM python:3.10-slim AS runtime
ARG CHARACTERS_UID=10001
ARG CHARACTERS_GID=10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    CHARACTERS_DATA_DIR=/var/lib/characters CHARACTERS_DEVELOPMENT=false
WORKDIR /app
COPY --from=builder /wheels /wheels
# rpg-kit: vendored wheel pinned by sha256, installed by exact path (never resolved by name).
COPY vendor/rpg_kit-0.1.1-py3-none-any.whl /vendor/
RUN echo "1cba45d139ae7a4abb571dd66b20755260de1303f5260f0f0e3c799684e835b1  /vendor/rpg_kit-0.1.1-py3-none-any.whl" | sha256sum -c - \
    && pip install --no-index --find-links=/wheels rpg-characters \
    && pip install --no-index --no-deps --force-reinstall /vendor/rpg_kit-0.1.1-py3-none-any.whl \
    && rm -rf /wheels /vendor \
    && test "$CHARACTERS_UID" -gt 0 \
    && test "$CHARACTERS_GID" -gt 0 \
    && (getent group "$CHARACTERS_GID" >/dev/null || groupadd --gid "$CHARACTERS_GID" characters) \
    && useradd --create-home --uid "$CHARACTERS_UID" --gid "$CHARACTERS_GID" characters \
    && install -d -m 0700 -o "$CHARACTERS_UID" -g "$CHARACTERS_GID" /var/lib/characters
USER characters
EXPOSE 8002
ARG RPG_VERSION=
ENV RPG_VERSION=$RPG_VERSION
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/healthz', timeout=4)" || exit 1
CMD ["sh", "-c", "umask 077; exec python -m rpg_characters.cli serve --host 0.0.0.0 --port 8002"]
