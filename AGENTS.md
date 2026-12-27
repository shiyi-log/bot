
# Telegram TRON Bot Project Rules

- Read `README.md`, `docs/backend-api.md`, and `skills/telegram-tron-bot/SKILL.md` before structural changes.
- Follow `docs/development-standards.md` for new work and review. Check `docs/refactor-plan.md` before extending a listed workflow.
- Keep the Django backend at the repository root and Vben under `frontend/`.
- Keep HTTP views, serializers, domain services, external adapters, and commands focused on their own responsibilities. Reuse existing behavior at its owning boundary before introducing another implementation or a shared abstraction.
- Define retry, replay, concurrency, and partial-failure behavior for state changes. Cover affected existing data and contracts with focused regression tests, and keep behavior changes reviewable separately from large moves.
- Keep local development within TCP ports `2000–2020`. Use frontend `2000` and backend `2001` as the preferred ports and keep automatic fallback within this range.
- Never commit `.env`, bot tokens, TRON API keys, wallet keys, Telegram sessions, or private identifiers beyond public update fields required by the app.
- As of 2.7.9 the application allows connectivity in every environment. Use business modules, bot enablement, credentials and recipient consent. Do not reintroduce a separate network switch or honor retired network denials.
- Do not run live Telegram or TRON commands during development or acceptance without explicit authorization. Isolate tests from external networks and use fake transports/providers.
- TRON support is read-only monitoring. Do not implement signing, transfers, payment execution, or wallet authorization.
- Update backend contract docs and frontend callers together.
- Keep Redis usage scoped to the documented feature. Define its key, expiry, and failure behavior. TRON scan cursors, events, alerts, and notice delivery state use the documented persistent Redis repository, which owns their atomicity and idempotency. Keep configuration and other database-owned state in the database.
- Record scope, compatibility, relevant tests, and any rollback steps in the PR. Run the applicable checks listed in the development standards before merging.
- Record material changes in `CHANGELOG.md` and `docs/version-record.md`.
