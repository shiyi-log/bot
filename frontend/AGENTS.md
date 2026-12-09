# Vben Frontend Rules

- Read the root `AGENTS.md`, `docs/development-standards.md`, `README.md`, and `docs/backend-api.md` before API or routing changes.
- Keep app-specific requests and typed DTOs in `apps/web-antd/src/api/`, admin routes in `apps/web-antd/src/router/routes/modules/admin.ts`, and domain UI in `apps/web-antd/src/views/telegram/`. Keep flow-specific state, child components, and composables close to their page.
- Use the existing Vben and Ant Design Vue components and established request client.
- Use typed requests and responses. Keep loading, error, and mutation state scoped to the relevant request or row. Guard rapid filter and pagination changes against stale results, and resolve URL-selected entities by exact ID when an options list is paginated.
- Use development port `2000` by default and proxy `/api` to `127.0.0.1:2001`. The root launcher selects alternative ports within `2000–2020` and configures the proxy for the chosen backend.
- Run the web-antd typecheck and build after frontend changes. Verify changed page flows with success, empty/error states, and rapid interactions where relevant.
