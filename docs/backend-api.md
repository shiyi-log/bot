# Backend API Contract

Base path: `/api/`. JSON is used for request and response bodies. The router, domain views, serializers and pagination live in `botcore/api/`.

This starter currently uses DRF's `AllowAny` permission so a newly generated Vben frontend can be integrated immediately. A production deployment must replace it with the project's authentication and authorization policy.

## Managed Docker deployment

- `GET /deployment-health/` checks that the running release can query the shared SQLite database. It returns `200` with `{version, status: "ok"}` or `503` when unavailable. Responses disable caching.
- `GET /api/deployment/` returns `authenticated`, `csrf_token`, `current_version`, `upgrade_version`, `rollback_versions`, `upgrade_error`, `rollback_error`, and `job`. Requests without a Django superuser session receive `authenticated=false`, a fresh CSRF token, and empty deployment fields. Authenticated callers receive the installed version, Fuwu targets, and the most recent job. Fuwu errors are independent for the two target lists.
- `POST /api/deployment/session/` accepts JSON `{username, password}` and returns `200` with a rotated `csrf_token` after establishing a Django superuser session. Invalid credentials or insufficient privileges return `403`. `DELETE /api/deployment/session/` ends the session and returns `204`.
- `GET /api/deployment/jobs/` returns `{current_version, job}` for authenticated polling without calling Fuwu. `POST /api/deployment/jobs/` accepts JSON `{action, source_version, target_version, confirm: true}` and returns `202` with `{job}` after queueing. Invalid input returns `400`, an absent session returns `401`, insufficient privileges or invalid CSRF returns `403`, and a stale source version, invalid target direction, or active job returns `409`. While switching, the managed server can briefly return `503` with `Retry-After` outside the health endpoint.

Send the returned `csrf_token` as `X-CSRFToken` with the same-origin session cookie on mutations, including login and logout. Job records contain `id`, `action`, `source_version`, `target_version`, `status`, and `message`. Statuses are `queued`, `preparing`, `switching`, `succeeded`, and `failed`. The Docker control process owns artifact verification, migration checks and recovery. See [managed deployment](managed-deployment.md) for setup and data boundaries.

## Dashboard

`GET /api/dashboard/summary/`

Returns `telegram_users`, `telegram_groups`, `telegram_bots`, `active_tron_addresses`, `total_balance_sun`, `tron_errors`, `bot_enabled`, `tron_monitor_enabled`, and `generated_at`. `bot_enabled` is true when at least one bot is enabled.

With `REDIS_URL` configured, the Telegram user and group counts and TRON statistics are cached for 10 seconds. `generated_at` is the timestamp of that statistics snapshot. `bot_enabled`, `telegram_bots`, and `tron_monitor_enabled` are read from the database on every request. With caching disabled or unavailable, statistics are computed directly from the database. Response fields and types are identical in both modes.

## Settings

- `GET /api/settings/`
- `PATCH /api/settings/`

Writable fields: `telegram_api_id`, `telegram_api_hash`, `tron_monitor_enabled`, `tron_api_url`, `tron_api_key_env_var`, `tron_api_key`, and `tron_poll_interval`. Telegram API Hash and TRON API Key are write-only; responses return only configured flags and masked previews. Telegram API ID and Hash use database values first and `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` as fallbacks. Telegram Hash is encrypted with the project Fernet helper; the TRON key remains plain text by explicit project policy. Telegram account login also requires `ENABLE_TELEGRAM_ACCOUNT_NETWORK=1`.

## Operation Logs

- `GET /api/logs/settings/` returns `{"operation_log_enabled": true, "tron_scan_log_enabled": true}` by default.
- `PATCH /api/logs/settings/` accepts one or both fields as explicit JSON booleans and returns both saved settings. Omitted fields retain their values. Repeating the same value is idempotent.
- `GET /api/logs/` returns `{count, next, previous, results}` with the newest log IDs first. Use `page` and `page_size` (maximum 100). Each item has `id`, `created_at` (ISO 8601 with an offset), `resource`, `action`, `status_code`, and `duration_ms`.

| `resource` | Recorded `action` values |
| --- | --- |
| `bots` | `create`, `update` (including enable and disable), `delete`, `clone` |
| `bot-buttons` | `create`, `update`, `delete` |
| `telegram-accounts` | `login_start`, `login_code`, `login_password`, `check`, `delete` |
| `tron-addresses` | `create`, `update`, `delete`, `check` |
| `settings` | `update_settings` |

`operation_log_enabled` is checked when an allowlisted request finishes. When enabled, an HTTP result (including errors) creates one record and one `operation.completed` console line. Each HTTP retry is a separate attempt. Reads, the log settings endpoint, and unregistered operations are excluded. Records contain only the fields above. Request content, original URLs, credentials, and operator and target identifiers are omitted. Disabling preserves history. The most recent 1,000 rows are retained, and insertion and pruning commit together. On a log storage error, the operation keeps its original response and the server emits a rate-limited warning with the error type.

`tron_scan_log_enabled` controls the start, batch and stop console events from `scan_tron_blocks`. The running command reads it when about to emit each eligible event. Existing verbosity and `--once` rules determine which batch events are eligible. Startup configuration and scan failures always retain their error output. The scanner uses normal output if the setting cannot be read.

## Telegram Client Accounts

- `GET /api/telegram-accounts/`
- `GET /api/telegram-accounts/{id}/`
- `DELETE /api/telegram-accounts/{id}/`
- `POST /api/telegram-accounts/login/start/`
- `POST /api/telegram-accounts/login/code/`
- `POST /api/telegram-accounts/login/password/`
- `POST /api/telegram-accounts/{id}/check/`

The account collection is read-only: generic `POST`, `PUT`, and `PATCH` return `405`. List queries use standard `page`, `page_size`, and `search`; search covers `phone`, `telegram_id`, `username`, `first_name`, `last_name`, and `label`. Login states are `pending`, `code_sent`, `password_required`, `logged_in`, `session_expired`, and `error`. Temporary `code_sent` and `password_required` accounts can be resumed, but only `logged_in` sessions can be checked. Login requests accept an international phone number and never return API Hash, phone-code hash, password, or StringSession. Real Telegram access is fail-closed until `ENABLE_TELEGRAM_ACCOUNT_NETWORK=1`; tests use fake Telethon clients.

Login steps return `account`, `account_id`, and `next_step` (`code`, `password`, or `complete`). A session check requires a `logged_in` account with a usable stored session. Other states return `400` before calling Telegram or changing the account. An authorized check refreshes the public profile and check time. Telegram reporting an expired or unauthorized session returns `200` with the updated `session_expired` account. A login or session result superseded by a concurrent change returns `409`. Refresh the account before retrying or resuming.

## Telegram Bots and Buttons

- `GET /api/bots/`
- `POST /api/bots/`
- `GET /api/bots/{id}/`
- `PATCH /api/bots/{id}/`
- `DELETE /api/bots/{id}/`
- `POST /api/bots/{id}/clone/`
- `GET /api/bot-buttons/`
- `POST /api/bot-buttons/`
- `GET /api/bot-buttons/{id}/`
- `PATCH /api/bot-buttons/{id}/`
- `DELETE /api/bot-buttons/{id}/`

Bot routes accept and return JSON. Writable bot fields are `name`, `username`, `telegram_id`, `token`, `token_env_var`, `enabled`, `welcome_enabled`, `welcome_message`, and `clone_enabled`. The optional `token` string is write-only. A nonempty token sets or replaces the stored credential, omitting `token` retains it, and an explicit empty string clears it. The database stores it encrypted with Fernet using `CONFIG_ENCRYPTION_KEY` or a key derived from `SECRET_KEY`. API responses exclude both plaintext and ciphertext.

`name` is the local label. Responses include the read-only `telegram_name`, which is `null` until the first successful profile sync. For enabled bots with usable credentials, the continuous worker saves the Telegram display name, username, and bot ID from `getMe`. Telegram may report no username, which is stored as an empty string. Existing clients can still supply `username` and `telegram_id`; the next successful sync verifies these fields against Telegram. Omitting them on a partial update preserves the current values. List search covers the local label, Telegram display name, username, Telegram ID, and token environment variable name. List and detail requests read the saved profile from the database.

`token_env_var` is an optional uppercase environment variable name for legacy configurations. New bots can leave it `null`. The stored token takes precedence. The environment variable supplies a fallback when there is no stored token, including after clearing it. An encrypted token that cannot be decrypted prevents use of that credential and its fallback.

Responses include a boolean `credential_configured` indicating whether a token is available for polling, and `credential_source` with `stored`, `environment`, or `null`. A stored token that cannot be decrypted reports `stored` with `credential_configured=false`. Responses also include read-only `button_count`, `clone_count`, and `cloned_from`. Supported welcome placeholders are `{first_name}`, `{last_name}`, `{username}`, `{user_id}`, `{group_title}`, and `{group_id}`.

The clone endpoint requires `clone_enabled=true` and copies the welcome configuration and buttons into a new disabled bot. The clone starts with no Telegram ID, username, or stored token. A unique legacy token environment variable name is generated unless one is supplied. Use the bot edit endpoint to save a separate token. The optional `billing_plan` field is reserved for future paid cloning. The response includes `billing.status=reserved` and `billing.provider=billing-not-configured`.

Button writable fields are `bot`, `text`, `url`, `module`, `placement`, `row`, `position`, and `enabled`. Use a URL with `module=""` for a link button. Use `module="tron_monitor"`, `"welcome"`, or `"clone"` with `url=""` for a Telegram module button. Creating a link can omit `module`. On `PATCH`, switching destinations requires setting the new destination and clearing the previous one. Responses include `url`, `module`, and `placement`.

`placement` accepts `inline` and `keyboard`. Omitting it on create defaults to `inline`. Omitting it on `PATCH` preserves the current placement. Each bot can use the same row and position in both placements. Within one placement, each row and position pair must be unique. Keyboard labels must be unique within the bot's keyboard and cannot start with `/`. Layout and label conflicts return field validation errors. An update superseded by a concurrent write returns `409`. Refresh the button before retrying. Filter bots by `enabled` and buttons by `bot`, `enabled`, or `placement`.

Enabled inline buttons appear beneath `/start`, first-private-interaction welcomes, and new-member welcomes. In private chats, `/start` and the first welcome also display any enabled reply keyboard keys in the input area. If both layouts are configured, the welcome carries the inline layout and a second message carries the reply keyboard. A reply-keyboard press sends its exact label as a message. The worker looks up the current enabled key for that bot and either replies with its URL or runs its configured module. Existing commands take priority. Disabled or deleted keys stop triggering their previous actions. A Telegram client can retain an older keyboard after all configured keys are removed.

The worker checks the current bot, button and module before dispatch. Welcome renders the configured template for the clicker when welcomes are enabled. Address monitoring prompts for `/monitor <address>` in private chat. It returns the saved public balances and timestamp for the exact monitored address. The command leaves monitoring configuration unchanged and performs no live TRON request. Cloning requires a private chat, an enabled clone button, `clone_enabled=true`, and the clicker's signed inline confirmation. It copies the template and both button layouts into a disabled bot without credentials. The database keeps one active clone record per source and requester.

Keyboard presses use the normal message receipt. The backend persists the action and planned replies together. When Telegram sends an update again after a partial failure, the worker retries only pending replies. An outgoing request with unknown result can be sent again under the existing reply retry policy.

The button and member pages search bot and group options through the paginated collection endpoints. A URL-selected bot or group uses its detail endpoint, so it can resolve beyond the first options page. An invalid or missing record leaves that filter unresolved until the operator changes it. The button editor saves to the bot verified for that form.

The management page's Start and Stop buttons write `enabled` on `PATCH /api/bots/{id}/`. The saved `enabled` value is the polling supervisor's source of truth at startup and during configuration refresh. Omitting `enabled` keeps the saved value on update. Supervisor shutdown stops workers and preserves the saved value for the next launch.

The response confirms the saved configuration. After committing an update that includes `enabled`, Django logs `bot.enabled_saved` at INFO with the local bot ID and saved setting. A running `run_bot` applies the configuration on its next check, confirms token availability, and reports the polling lifecycle separately.

## Telegram Users and Groups

- `GET /api/users/`
- `GET /api/users/{id}/`
- `GET /api/groups/`
- `GET /api/groups/{id}/`
- `GET /api/members/`
- `GET /api/members/{id}/`

List responses use `{count, next, previous, results}`. Use `page` and `page_size` (maximum 100) for pagination and `search` for text search.

User filters: `is_active`, `is_bot`, `language_code`. User ordering fields: `telegram_id`, `first_seen_at`, `last_seen_at`, `message_count`.

Group filters: `is_active`, `group_type`. Group ordering fields: `telegram_id`, `first_seen_at`, `last_seen_at`, `message_count`.

Group responses include `member_count`, which counts distinct users who have spoken in that group. Member records are scoped to the receiving bot and are created or refreshed only from normal content messages in a group or supergroup. Joining alone, private chats, channel posts, service-only updates, and anonymous `sender_chat` messages do not create membership records. Username and name snapshots update on the member's next qualifying group message.

Member responses include `bot` and `bot_name`. Member filters: `bot`, `group`, `group__telegram_id`, `user`, and `user__telegram_id`. Member ordering fields: `first_spoke_at`, `last_spoke_at`, and `message_count`. Search covers group ID/title, Telegram user ID, username, first name, and last name.

## TRON Addresses

- `GET /api/tron/addresses/`
- `POST /api/tron/addresses/`
- `GET /api/tron/addresses/{id}/`
- `PATCH /api/tron/addresses/{id}/`
- `DELETE /api/tron/addresses/{id}/`
- `POST /api/tron/addresses/{id}/check/`

Writable fields are `address`, `label`, and `enabled`. `address` must be a valid TRON Base58Check address. Balance, USDT balance, latest transaction, status, error, and check timestamps are monitor-owned read-only fields. `usdt_balance_sun` stores TRC20 USDT in its 6-decimal smallest unit. The `check` action performs one read-only account snapshot and requires `ENABLE_TRON_NETWORK=1` plus a configured key.

Checks and scheduled polls share a snapshot writer. A completed check whose start time precedes a stored check returns the stored, newer snapshot. Polling can initialize an empty permission snapshot, and the confirmed block scanner applies subsequent permission changes. An address edited or deleted during a manual check returns `409`. Provider failures return `502` with a generic response and save a sanitized error type or HTTP status when the check is still current.

Filters: `enabled`, `status`. Search fields: `address`, `label`. Ordering fields: `created_at`, `updated_at`, `last_checked_at`, `balance_sun`.

## TRON Alerts

`GET /api/tron/alerts/` is a read-only paginated alert feed. Generic `POST`, `PUT`, `PATCH`, and `DELETE` are not available. Each result includes `address`, `address_value`, `address_label`, `alert_type`, optional `block_number`/`block_timestamp`/`tx_id`, `event_index`, `previous_value`, `current_value`, and `created_at`.

Alert types:

- `resource_changed`: A manual check or `monitor_tron` stores the first Energy/Bandwidth snapshot as a silent baseline, then records changes with before/after values. Reapplying the current snapshot creates no additional alert. The resource alert and snapshot commit together.
- `authorization_changed`: `scan_tron_blocks` records a successful standard TRC20 `approve(address,uint256)` call made by a monitored owner address. `current_value.amount_raw` is the token contract's unscaled integer encoded as a decimal string, so JavaScript clients do not lose `uint256` precision.
- `permission_changed`: `scan_tron_blocks` records a successful `AccountPermissionUpdateContract` for a monitored address and stores normalized owner, witness, active, threshold, key, weight, and operations data.

Filters: `alert_type`, numeric `address`, and `block_number`. Search covers transaction ID, monitored address, and label. Ordering fields: `created_at`, `block_number`.

Alerts are persisted and displayed in the TRON address management page. This template does not currently push these alerts to a Telegram chat, because no alert-recipient contract is configured. Detection is read-only and never signs or submits a chain transaction.

## Runtime Boundaries

`GET /api/tron/events/` provides a read-only paginated view of scanner events. It supports `currency`, `block_number`, `from_address`, `to_address`, and search by transaction/address.

Running `python manage.py run_bot` directly requires `ENABLE_TELEGRAM_NETWORK=1`, including with `--once` and `--bot-id`. In continuous mode it checks bot configuration about every two seconds, runs eligible bots concurrently and waits when none are eligible. It applies enable, disable and token changes per bot. An in-flight request or update handler may finish before the worker exits, and a replacement worker waits for the previous one to exit. Use repeatable `--bot-id ID` to limit the managed bots. In `--once` mode the command reads a single configuration snapshot, requires at least one enabled bot with a usable token and fetches one batch per eligible bot. Polling persists the public user/group identity from updates, tracks first interaction per bot, records speaking membership per bot, supports `/start`, `/id`, and `/chatid`, welcomes a first private interaction, and welcomes new group members.

Message effects and pending replies commit together. A database receipt covers the local bot, Telegram bot identity and update ID for 48 hours. A reply is removed from pending state when Telegram confirms delivery or explicitly rejects it with HTTP/API `400` or `403`. Other failures leave the reply pending, hold the polling offset at the unprocessed update, and allow the worker to resume the unsent portion after retry or restart. A timeout or crash after Telegram accepts a reply can cause that reply to be sent again. Receipt cleanup runs when the bot receives updates again. Completed receipts contain no chat payload.

The poller subscribes to message and callback query updates. Module callbacks share the update receipt and pending reply mechanism. The worker acknowledges recognized clicks separately. A failed acknowledgement leaves the committed operation and pending reply available for normal delivery. Group clicks for private modules return a private-chat prompt without querying monitoring data or creating a clone.

After migrations, `python3 run.py` starts a continuous polling supervisor alongside Django and Vite if both Web services bind to loopback IP addresses. It resumes polling bots with `enabled=true` and a usable token, including existing enabled records. Disabled bots are skipped before a Telegram transport is created. The supervisor waits when no bot qualifies. If either binding is non-loopback, supply `--with-bot` to start the same supervisor.

The launcher uses a Unix process lock keyed by the absolute SQLite database path. A second launcher using the same database logs the contention once and waits to take over when the current holder exits. A direct `run_bot` invocation runs outside that lock. Use one launch method for a given database.

Each continuous poller obtains its public bot identity with `getMe` and logs successful startup at INFO after its first successful `getUpdates` response, including an empty batch. That line shows the bot's database ID, Telegram display name, username when available, and Telegram bot ID. The public bot ID identifies the update stream for deduplication. Failed identity queries or polls are retried with the existing delay. This startup check applies to continuous mode.

Continuous pollers also refresh the saved profile about every five minutes between polls. If a refresh fails, the worker retains the last saved profile and retries separately from message polling. A response for a removed or stopped bot or for an old token is discarded. If another row already owns the returned Telegram ID, both rows keep their current profile and the worker records a limited warning. Profile sync keeps the local label and configuration timestamp. Stopped bots keep the last saved profile, and single-batch polling does not fetch a profile.

The default INFO output includes stop requests, completed worker stops and a timestamped line for each handled message with the bot's database ID, any recognized command, and the number of replies sent. With the launcher, this output shares the Django and Vite console. Add `--debug`, or use `--verbosity 2` when running `run_bot` directly, for polling request and batch timing, including requests that return no updates. Logs omit Telegram tokens, chat contents, and IDs of users and chats from updates.

`python manage.py monitor_tron` requires `ENABLE_TRON_NETWORK=1`, a configured database Key or the environment variable named by `tron_api_key_env_var`, and `tron_monitor_enabled=true`. It uses `tron_api_url`, performs read-only balance/transaction/account-resource polling, rotates multiple keys, and retries the next key on HTTP 401. Provider failures remain isolated per monitored address. The first resource snapshot is a baseline; later Energy/Bandwidth changes create `TronAlert` records. Both commands support `--once`. Without the explicit network flag they stop with an error before making a request.

`python manage.py scan_tron_blocks` is an independent read-only scanner. It requires `ENABLE_TRON_NETWORK=1` and the same API key configuration, keeps a `TronBlockCursor`, and scans confirmed blocks (`--confirmations`, default 20). Only transactions with an explicit all-`SUCCESS` result are parsed. It stores matching TRX/TRC20 USDT transfers in `TronTransferEvent`, and successful standard TRC20 approvals or account-permission updates for enabled monitored addresses in `TronAlert`. Transfers are idempotent by `tx_id` and `event_index`; chain alerts are idempotent by monitored address, alert type, `tx_id`, and `event_index`. It fetches and parses a block before taking a write lock, then rechecks the cursor. Each accepted block's events, alerts, permission snapshot, and cursor advance share one database transaction. SQLite serializes the write section with a database-specific Unix file lock. Databases with row-lock support use `select_for_update`. The command supports bounded `--batch-size` and performs no signing, transfer, payment, authorization execution, or Telegram delivery.
