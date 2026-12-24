# the BearPond HTTP server image; build from the repository root with:
#
#     DOCKER_BUILDKIT=1 docker build -f docker/Dockerfile \
#       --secret id=packrat_api_key,src=$HOME/.config/packrat/credentials.env \
#       -t bearpond:local .
#
# Everything BearPond stores (SQLite database when BEARPOND_DATABASE_URL is unset, content-addressed objects, and any
# optional server.yaml) lives under /data. The container can run as any deployment-time UID:GID via Docker `user:` /
# `--user` without root, backed by tini and libnss_wrapper.

ARG PYTHON_VERSION=3.13

FROM python:${PYTHON_VERSION}-slim-bookworm AS builder
ARG PACKRAT_URL="https://packrat.quantelligent.ai"

WORKDIR /build
RUN python -m venv /opt/bearpond \
    && /opt/bearpond/bin/pip install --no-cache-dir --upgrade pip setuptools

COPY bearpond-protocol bearpond-protocol
COPY bearpond-server bearpond-server
COPY bearpond-http bearpond-http

# install bearpond and its barnowl-* dependencies using a transient BuildKit secret so no API key enters any layer
RUN --mount=type=secret,id=packrat_api_key,required=true \
    --mount=type=cache,target=/root/.cache/pip \
    set -eu; \
    key="$(sed -n -e 's/^[[:space:]]*PACKRAT_API_KEY=[[:space:]]*//p' -e '/^[[:space:]]*#/d' -e '/=/d' -e '/[^[:space:]]/p' /run/secrets/packrat_api_key | head -n 1 | tr -d '\r\n ')"; \
    test -n "$key"; \
    base="${PACKRAT_URL%/}"; \
    host="${base#https://}"; \
    host="${host#http://}"; \
    case "$base" in http://*) scheme="http" ;; *) scheme="https" ;; esac; \
    PIP_EXTRA_INDEX_URL="${scheme}://__token__:${key}@${host}/pypi/main/simple/" \
        /opt/bearpond/bin/pip install --no-compile \
        ./bearpond-protocol \
        "./bearpond-server[postgres]" \
        ./bearpond-http \
    && /opt/bearpond/bin/python -m compileall -q /opt/bearpond

FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

# tini reaps child processes and forwards signals; libnss-wrapper lets the container run as any deployment-time UID:GID
# while keeping Python/libpq passwd and group lookups working without root; the system `bearpond` user provides a
# non-root default when no runtime `--user` override is supplied (no hardcoded numeric UID/GID in the image).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tini ca-certificates libnss-wrapper \
    && rm -rf /var/lib/apt/lists/* \
    && nss_so="$(echo /usr/lib/*-linux-gnu/libnss_wrapper.so)" \
    && test -f "$nss_so" \
    && ln -sf "$nss_so" /usr/local/lib/libnss_wrapper.so \
    && groupadd --system bearpond \
    && useradd --system --gid bearpond --home-dir /tmp --no-create-home --shell /usr/sbin/nologin bearpond \
    && mkdir -p /data \
    && chown bearpond:bearpond /data

COPY --from=builder /opt/bearpond /opt/bearpond
COPY docker/entrypoint.sh /opt/bearpond/entrypoint.sh

ARG BUILD_VERSION=""
ARG BUILD_COMMIT=""
ARG BUILD_TIME=""
RUN chmod 0755 /opt/bearpond/entrypoint.sh \
    && chmod -R a+rX /opt/bearpond \
    && if [ -n "$BUILD_VERSION" ]; then \
        /opt/bearpond/bin/python -c 'import json, os, pathlib; pathlib.Path("/opt/bearpond/build-info.json").write_text(json.dumps({"version": os.environ["BUILD_VERSION"], "commit": os.environ.get("BUILD_COMMIT") or None, "builtAt": os.environ.get("BUILD_TIME") or None}, indent=2) + "\n", encoding="utf-8")' \
        && chmod 0644 /opt/bearpond/build-info.json; \
    fi

ENV PATH="/opt/bearpond/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    BEARPOND_CONFIG_DIR=/data \
    BEARPOND_HOST=0.0.0.0 \
    BEARPOND_PORT=8000

VOLUME /data
EXPOSE 8000
USER bearpond:bearpond
WORKDIR /data

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["/opt/bearpond/bin/python", "-c", "import os, sys, urllib.request; port = os.environ.get('BEARPOND_PORT', '8000'); resp = urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=4); sys.exit(0 if resp.status == 200 else 1)"]

ENTRYPOINT ["tini", "--", "/opt/bearpond/entrypoint.sh"]
CMD ["/opt/bearpond/bin/bearpond-http", "serve"]
