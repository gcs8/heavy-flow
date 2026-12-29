# python:3.12-slim, pinned to its multi-platform index digest.
FROM docker.io/clickhouse/clickhouse-server:26.8.73.10@sha256:561b5a6c558dd63670dfcba1bdc4d5994400676fe042231004d1f113f7715272 AS client
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS app

LABEL org.opencontainers.image.title="Heavy Flow" \
      org.opencontainers.image.description="Network traffic summary UI and read-only API" \
      org.opencontainers.image.url="https://github.com/gcs8/heavy-flow" \
      org.opencontainers.image.source="https://github.com/gcs8/heavy-flow" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# A fixed numeric identity, never root.
RUN groupadd --system --gid 10001 heavy-flow \
    && useradd --system --no-log-init --uid 10001 --gid 10001 \
        --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin heavy-flow

COPY requirements.lock ./
RUN PIP_CONFIG_FILE=/dev/null python -m pip --isolated install --no-cache-dir --index-url https://pypi.org/simple --require-hashes --only-binary=:all: -r requirements.lock

COPY sql/rollup.sql sql/classified.sql sql/reader.sql sql/check.sql ./sql/
COPY install/prepare.py install/asn_refresh.py ./
# Compose seeds named volumes with these owners. The web process needs only reader.
RUN install -d -o 10001 -g 10001 -m 700 /outlet /orchestrator /state /bootstrap /reader /backup /https \
    && install -d -o 10001 -g 10001 /asn /run/akvorado
COPY LICENSE THIRD_PARTY_NOTICES.md ./
COPY app ./app
# The second command fails the build if a base image ever comes without time zones.
RUN python -m compileall -q /app/app && python -c "from app.config import Settings; Settings()"

ARG COMMIT=unknown
ENV HEAVY_FLOW_COMMIT=$COMMIT

EXPOSE 8080

USER 10001:10001

# Managed mode must see the socket peer, never a forwarded address. Keep
# callback codes and query strings out of access logs. Preserve the old argv otherwise.
CMD ["sh", "-c", "if [ \"${HEAVY_FLOW_STATE_DIR+x}\" ]; then set -- \"$@\" --no-proxy-headers --no-access-log; fi; exec uvicorn \"$@\"", "uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--limit-concurrency", "1000"]
# Only the worker ships the native ClickHouse client.
FROM app AS worker
LABEL org.opencontainers.image.title="Heavy Flow Worker" \
      org.opencontainers.image.description="Collector settings, ClickHouse setup and backups" \
      org.opencontainers.image.licenses="MIT AND Apache-2.0"
COPY install/*.sh /ops/
COPY --link --from=client /usr/bin/clickhouse /usr/local/bin/clickhouse

FROM app
