---
name: telegram-tron-bot
description: Maintain and extend this Django, Vben, Telegram Bot API, and TRON address monitoring starter. Use when working in the telegram-tron-bot-template repository on bot welcome messages, Telegram user, group, or speaking-member identity capture, TRON read-only monitoring, Django REST APIs, Vben admin pages, runtime commands, tests, or version records.
---

# Telegram TRON Bot

Work from the repository root. Keep Django at the root and Vben under `frontend/`.

## Workflow

1. Read `README.md`, `docs/development-standards.md`, `docs/backend-api.md`, `CHANGELOG.md`, and `git status --short` before editing. Check `docs/refactor-plan.md` before extending a listed workflow.
2. Preserve the API contract. Update backend serializers, `docs/backend-api.md`, frontend types, and callers together when a contract changes.
3. Allow network access by default in every environment. Isolate automated tests using fake transports and providers. Encrypt bot tokens at rest with the project encryption helper. Never put real bot tokens or TRON API keys in source, logs, fixtures, API responses, or commits.
4. Treat Telegram IDs as 64-bit values. Persist only public update fields needed by the application.
5. Create or refresh group membership only from normal content messages in groups and supergroups. Do not infer membership from join/service updates, private chats, channels, or anonymous `sender_chat` messages.
6. Keep TRON polling read-only. Do not add signing, transfers, private keys, wallet authorization, or payment execution to this starter.
   Resource monitoring may persist Energy/Bandwidth baselines and change alerts. The block scanner may parse successful standard TRC20 `approve` calls and `AccountPermissionUpdateContract` values into a read-only alert feed, but it must never submit either operation.
7. Use `[IP]:2001` for Django and `[IP]:2000` for Vben by default. The root launcher selects alternate ports within `2000–2020`.
8. Add focused backend tests for bot/runtime changes. Run frontend typecheck and build for UI/API changes.
9. Record user-visible changes in `CHANGELOG.md` and `docs/version-record.md`.
10. Keep Telegram client-account login separate from Bot API polling and background listeners. Encrypt API Hash, phone-code hash, and StringSession with the project encryption helper, and never return or log them.

## Commands

```bash
uv sync
uv run python manage.py migrate
uv run python manage.py runserver [IP]:2001
uv run python manage.py test botcore.tests
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
```

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm --filter @vben/web-antd dev --host [IP]
pnpm --filter @vben/web-antd typecheck
pnpm --filter @vben/web-antd build
```

## Runtime Boundaries

Apply the following connectivity rules from 2.7.9. For earlier releases, use the documentation shipped with the installed version.

- The application schedules Telegram polling from the `telegram` business module and each bot’s enabled state and credentials. The retired network switches and legacy environment flags do not prevent a live connection. Use an isolated test database, fake transports and blocked outbound connectivity for tests. Keep polling ownership and credential precedence intact.
- Manual login and session checks require the `accounts` module and valid API ID/API Hash. Background listening also requires user consent. Manual login alone does not authorize listening. Use fake Telethon clients in tests.
- Keep account login state resumable across `code_sent` and `password_required`, but do not run session checks against those temporary states.
- Keep welcome messages and URL inline buttons scoped per bot. Attach buttons only to `/start` and welcome messages.
- TRON scanning requires the TRON monitoring module, a configured API key and persistent Redis. Only periodic resource sampling additionally requires `tron_monitor_enabled=true`. Keep tests offline with fake providers.
- Treat the first resource snapshot as a silent baseline. Keep chain alerts idempotent and expose them through the read-only `/api/tron/alerts/` contract. No Telegram alert recipient is configured by default.
- Distinguish fake/local validation from real Telegram or TRON verification in every report.
- Replace DRF `AllowAny` before any production deployment.
