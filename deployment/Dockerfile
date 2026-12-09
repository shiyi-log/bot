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

COPY bot_deploy /opt/bot-deploy/bot_deploy

USER bot
CMD ["python", "-m", "bot_deploy"]
