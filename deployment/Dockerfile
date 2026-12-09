FROM node:22.22.0-bookworm-slim AS version-ui

WORKDIR /build/frontend
ENV CI=true npm_config_registry=https://registry.npmjs.org
RUN npm install --global pnpm@10.33.0
COPY frontend/ ./
RUN --mount=type=cache,id=bot-vben-pnpm,target=/pnpm/store \
    pnpm install --frozen-lockfile --store-dir /pnpm/store
RUN sed -i 's|^VITE_BASE=.*|VITE_BASE=/version-management/|; s|^VITE_ARCHIVER=.*|VITE_ARCHIVER=false|' \
      apps/web-antd/.env.production \
    && pnpm --filter @vben/web-antd build

FROM python:3.12-slim

ENV PYTHONPATH=/opt/bot-deploy \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BOT_DEPLOY_ROOT=/var/lib/bot \
    UV_NO_MANAGED_PYTHON=1 \
    UV_CACHE_DIR=/var/lib/bot/uv-cache

RUN pip install --no-cache-dir 'uv==0.13.13' \
    && pip install --no-cache-dir --target=/opt/bot-deploy 'gunicorn==27.0.1' 'whitenoise==6.12.0' \
    && groupadd --system --gid 10001 bot \
    && useradd --system --uid 10001 --gid bot --no-create-home bot \
    && install -d -m 0700 -o bot -g bot /var/lib/bot

COPY deployment/bot_deploy /opt/bot-deploy/bot_deploy
COPY --from=version-ui /build/frontend/apps/web-antd/dist /opt/bot-version-ui

USER bot
CMD ["python", "-m", "bot_deploy"]
