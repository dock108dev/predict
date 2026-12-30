FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.14-alpine@sha256:9d944bbbe74e157fd2489f44c5217fdf29c5edde90a11f1a99626570ae0ce193 AS base
WORKDIR /predict
# Keep both stages on the same signed Alpine package revisions. A
# superseded revision requires a reviewed refresh, never a floating upgrade.
RUN apk fetch --no-cache --output /tmp \
        busybox=1.38.0-r13 busybox-binsh=1.38.0-r13 ssl_client=1.38.0-r13 sqlite-libs=3.54.1-r2 \
    && sha256sum /tmp/*.apk \
    && apk add --no-network --no-cache /tmp/*.apk \
    && rm /tmp/*.apk \
    && rm -rf /usr/local/lib/python3.14/ensurepip /usr/local/lib/python3.14/site-packages/pip \
        /usr/local/lib/python3.14/site-packages/pip-*.dist-info \
        /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.14

FROM base AS dependencies
ENV UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra stream --no-install-project --no-build

FROM base AS runtime
ENV PATH=/predict/.venv/bin:$PATH PYTHONPATH=/predict PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir -p /predict/.local && chown 10001:10001 /predict/.local
COPY --from=dependencies /predict/.venv .venv
COPY app app
COPY deploy/check-health.py deploy/check-health.py
COPY scripts/live_coverage_census.py scripts/pipeline_storage_report.py scripts/sgo_runtime_census.sql scripts/
USER 10001:10001

FROM runtime AS collector
ENV PREDICT_COLLECTOR_SUPERVISED=1
CMD ["python", "-m", "app.collection.data_runtime", "--current-config", "/predict/.local/predict-current-config.json"]

FROM runtime AS archive
CMD ["python", "-m", "app.storage.odds_archive_export"]

FROM runtime AS web
USER root
RUN mkdir -m 0700 /predict/prepared && chown 10001:10001 /predict/prepared
USER 10001:10001
COPY deploy/compose.yml deploy/predict.Caddyfile deploy/release.sh deploy/managed-config.py deploy/image-cleanup.py deploy/managed/
COPY deploy/offsite/ deploy/offsite/
CMD ["python", "-m", "app.dashboard.web_runtime", "--owner-socket", "/run/predict-owner-proxy/web.sock", "--port", "8784"]
