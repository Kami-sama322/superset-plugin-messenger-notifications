# ---- Stage 1: Superset sources + patches + frontend build ----
FROM node:22-trixie-slim AS frontend-builder

ENV PUPPETEER_SKIP_CHROMIUM_DOWNLOAD=true \
        NODE_OPTIONS=--max_old_space_size=8192

# git/python3 — for cloning sources, patch — for applying core patches
RUN apt-get update && apt-get install -y --no-install-recommends \
        git python3 patch rsync build-essential zstd ca-certificates jq \
    && rm -rf /var/lib/apt/lists/*

ARG SUPERSET_BRANCH=6.1.0

RUN git clone --depth 1 --branch ${SUPERSET_BRANCH} \
        https://github.com/apache/superset.git /build/superset

WORKDIR /build/superset

# Only what install.sh needs — driver/README/compose changes must not
# invalidate the expensive npm install + build cache layers below
COPY install.sh /build/messenger-notifications/install.sh
COPY patches/ /build/messenger-notifications/patches/
COPY files/ /build/messenger-notifications/files/

RUN chmod +x /build/messenger-notifications/install.sh \
    && /build/messenger-notifications/install.sh /build/superset

WORKDIR /build/superset/superset-frontend

RUN mkdir -p /build/superset/superset/static/assets \
    && npm install --no-audit --no-fund

RUN npm run build

# ---- Stage 2: production image ----
FROM apache/superset:6.1.0

USER root

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential libldap2-dev libsasl2-dev python3-dev \
    && uv pip install psycopg2-binary redis python-ldap playwright \
    && playwright install-deps \
    && playwright install chromium \
    && chmod -R a+rX /opt/playwright \
    && rm -rf /var/lib/apt/lists/*

# Russian Trusted Root CA (Mincifry): platform-api2.max.ru serves a
# Mincifry-rooted TLS chain that certifi lacks. The merged bundle keeps
# the Mozilla roots (Pachca/Telegram) and adds the RU root (Max).
COPY certs/russian-trusted-root-ca.pem /tmp/russian-trusted-root-ca.pem
RUN CERT=$(find /app/.venv -name cacert.pem -path '*certifi*' | head -1) \
    && mkdir -p /app/certs \
    && cat "$CERT" /tmp/russian-trusted-root-ca.pem > /app/certs/ca-bundle.pem \
    && rm /tmp/russian-trusted-root-ca.pem
ENV REQUESTS_CA_BUNDLE=/app/certs/ca-bundle.pem

# Backend overlay: patched core files from stage 1 (same overlay pattern as
# translations/ru: /app/superset is the package source tree in the base image)
COPY --from=frontend-builder --chown=superset:superset \
    /build/superset/superset/reports/models.py \
    /build/superset/superset/reports/schemas.py \
    /app/superset/reports/
COPY --from=frontend-builder --chown=superset:superset \
    /build/superset/superset/reports/notifications/__init__.py \
    /build/superset/superset/reports/notifications/messenger.py \
    /app/superset/reports/notifications/
COPY --from=frontend-builder --chown=superset:superset \
    /build/superset/superset/views/base.py \
    /app/superset/views/

# Driver package for messenger channels (Pachca, Telegram, Max)
COPY --chown=superset:superset \
    pythonpath/messenger_notifications /app/pythonpath/messenger_notifications

COPY superset_config.py /app/pythonpath/superset_config.py
ENV SUPERSET_CONFIG_PATH=/app/pythonpath/superset_config.py

RUN rm -rf /app/superset/static/assets/*

COPY --from=frontend-builder /build/superset/superset/static/assets/ /app/superset/static/assets/
RUN chown -R superset:superset /app/superset/static/assets /app/pythonpath

USER superset
