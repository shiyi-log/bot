# Backend API Contract

Base path: `/api/`. JSON is used for request and response bodies. The router, domain views, serializers and pagination live in `botcore/api/`.

Telegram IDs in bot, account, user, group, and member responses use JSON integers within the JavaScript safe integer range. IDs outside `[-9007199254740991, 9007199254740991]` are formatted as decimal strings. This also applies to `group_telegram_id` and `telegram_user_id`. Database record IDs and foreign-key IDs are unaffected. The bot write API accepts an integer or a decimal string for `telegram_id` and stores a signed 64-bit integer. Clients sending an ID outside the safe integer range should send it as a string. Null values remain null.

## Backoffice session and permissions

`GET /api/backoffice/session/` returns `authenticated`, `local_access`, `user`, `capabilities`, and `csrf_token` with caching disabled. The authenticated profile contains `id`, `username`, and `name`. `POST` accepts JSON with `username` and `password` and returns the refreshed status. `DELETE` signs out and rotates the CSRF token. Send the same-origin session cookie and `X-CSRFToken` on writes, including login and logout.

`POST` password login shares its rate limits with Django Admin, private support, and managed deployment. In formal mode the server returns `429` with `Retry-After` when a limit is exceeded, or `503` when the rate-limit store is unavailable. The application rejects these requests before checking credentials. Session lookup, existing sessions, and logout remain available. [Limits and storage](managed-deployment.md#后台登录限流)

`DJANGO_ENV=production` enables the session gate and secure cookies. `BOT_BACKOFFICE_REQUIRE_AUTH=1` enables the same permission checks on loopback HTTP for acceptance testing. Eligible loopback development requests can bootstrap a local identity. Forwarded requests must authenticate. Business APIs return `401` without an effective session, `403` for forbidden roles, fields or CSRF, and retain endpoint validation statuses after authorization. The server derives capabilities from the current account and its role groups. Each role group must have its exact name and its own role permission marker. A legacy group name or a direct user permission conveys no role. [Role matrix](access-control-matrix.md)

Operators can patch the documented bot display and lifecycle fields, but edits containing credential or identity fields are rejected as a whole. Operator bot responses and search omit the credential environment variable name. Operators can create TRON monitor addresses, update their label or enabled state, and run a manual read-only check. Settings, credentials, account login, runtime connections and version switching remain superuser operations. Commerce reviewers use the dedicated Django Admin recharge view and its approval or rejection action.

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

Writable fields include `telegram_api_id`, `telegram_api_hash`, `tron_monitor_enabled`, `tron_api_url`, `tron_api_key_env_var`, `tron_api_key`, `tron_api_key_append`, and `tron_poll_interval`. Telegram API ID and Hash use database values first and `TELEGRAM_API_ID`/`TELEGRAM_API_HASH` as fallbacks. Telegram Hash is write-only and is encrypted with the project Fernet helper. Telegram account login also requires `ENABLE_TELEGRAM_ACCOUNT_NETWORK=1`.

`tron_poll_interval` controls the `monitor_tron` address checks. The continuous block scanner follows the node's latest height independently by default.

Both TRON credential fields are write-only. `tron_api_key` replaces the stored value and an empty string clears it. `tron_api_key_append` adds keys to the current database list. Separate entries by whitespace, commas, or semicolons, including Chinese commas and semicolons. Appending preserves the existing order and skips duplicates, including on retry. Omit both fields to keep the stored value. Sending both returns `400` and saves no changes. Concurrent settings writes apply in database write order, and each append uses the latest committed list. The TRON keys remain plain text in the database by explicit project policy.

The response returns `tron_api_key_configured` and `tron_api_key_previews`, an ordered array with one masked value per effective key. The legacy `tron_api_key_preview` returns the first masked value or an empty string. `tron_api_key_source` is `stored`, `environment`, or `null` when no effective key is configured. The environment variable is a fallback until a database value takes precedence. Appending the first database key does not copy any environment keys to the database. Django requires `CONFIG_ENCRYPTION_KEY` at startup with `DEBUG=0` for encrypted Telegram credentials. The TRON provider reads its configured API key directly from the database or the designated environment variable.

The TRON provider sends `TRON-PRO-API-KEY` on the initial request to the configured endpoint. Redirected requests omit this header. Set `tron_api_url` to the final API base URL when the destination requires an API key.

The environment variable defaults to `TRONGRID_API_KEY` and accepts the same separators as the stored list. Concurrent workers share a key rotation that advances when the client issues a request. HTTP 401 temporarily excludes the rejected key from that rotation and can trigger a new request to the configured endpoint with the next available key. HTTP 429 or HTTP 403 with a valid `Retry-After` sets a shared deadline for new requests. A JSON response with `success: false` and `statusCode: 429` follows the same backoff as HTTP 429. Requests already in flight may still finish. `Retry-After` accepts a delay in seconds or an HTTP date. A 429 without a valid delay uses bounded exponential backoff with jitter. Once the deadline passes, the next request prefers the next available key in the rotation. Keys on the same TronGrid account share its rate limits.

## Runtime Connections

`GET /api/runtime-connections/` returns `database`, `redis`, `restart_required`, and a masked `csrf_token`. Each connection object contains `configured`, `source` (`environment`, `settings`, or `default`), and `editable`. These fields describe the saved configuration. `restart_required` compares it with the connections loaded by the current process. Responses disable caching and omit connection strings.

`PATCH /api/runtime-connections/` accepts `database_url` and `tron_redis_url` as write-only JSON strings. An omitted field keeps its saved value. An empty string uses SQLite for the database or the existing `REDIS_URL` fallback for TRON. Successful saves return the same status shape. Invalid URIs return `400` with `field_errors`. A process environment override returns `409`. These two errors leave both saved values intact. A file access failure returns `503` with a generic error.

Both operations require a Django superuser session or an eligible loopback request from the local development launcher. For `PATCH`, use the returned token as `X-CSRFToken` and send the same-origin session and CSRF cookies. Fuwu managed deployments return `403` with `runtime_connections_unavailable`. [Django CSRF protection](https://docs.djangoproject.com/en/5.2/ref/csrf/)

The local settings file is `.runtime-connections.json`. Access is limited to its owner and concurrent writes merge fields under a file lock. Explicit process environment values take precedence over saved settings, which take precedence over `.env` defaults. The endpoint validates URI syntax and saves configuration for process startup. Stop all Bot processes before restarting with the new configuration. When moving a database, migrate existing data and keep the corresponding `TRON_REDIS_PREFIX`.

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

`tron_scan_log_enabled` controls the start, progress, completion and stop console events from `scan_tron_blocks`. Progress is reported at the first successful commit and then at most once every ten seconds while processing blocks in continuous mode. Both `tron.scan_progress` and `tron.scan_finished` report the chain tip sampled for that pass in `latest` and the most recent committed Redis cursor height in `last_scanned_block`. The Chinese console labels them 「最新区块」 and 「当前区块」. An unknown committed height is `null` in structured output and 「无」 in the Chinese console. Progress output also includes the scan target as `confirmed_height` in structured mode. The running command reads the switch before each eligible event. Startup configuration and scan failures always retain their error output.

A committed startup skip emits the warning `tron.scan_backlog_skipped` regardless of the scan log switch. It records the sampled chain tip as `latest`, the committed height as `last_scanned_block`, and the skipped range and count as `first_skipped_block`, `last_skipped_block`, and `skipped`. The default console uses Chinese labels.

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

Bot routes accept and return JSON. Writable bot fields are `name`, `username`, `telegram_id`, `token`, `token_env_var`, `enabled`, `welcome_enabled`, `welcome_message`, `clone_enabled`, `reply_keyboard_visible`, and `inline_buttons_visible`. The optional `token` string is write-only. A nonempty token sets or replaces the stored credential, omitting `token` retains it, and an explicit empty string clears it. The database stores it encrypted with Fernet using `CONFIG_ENCRYPTION_KEY`. `SECRET_KEY` is required in all environments and governs Django signing. Explicit `DEBUG=1` permits legacy key derivation from `SECRET_KEY` when the encryption key is absent. For an existing database that used the fallback, set `CONFIG_ENCRYPTION_KEY` to the original signing key before rotating `SECRET_KEY`. API responses exclude both plaintext and ciphertext.

`reply_keyboard_visible` and `inline_buttons_visible` are independent booleans. Existing bots and new bots with omitted fields default to `true` for both. On update, each omitted field keeps its saved value. The button settings page sends the single changed field in `PATCH /api/bots/{id}/`. Repeating the same value has the same effect, and writes to one flag leave the other flag and individual button configuration intact.

`name` is the local label. Responses include the read-only `telegram_name`, which is `null` until the first successful profile sync. For enabled bots with usable credentials, the continuous worker saves the Telegram display name, username, and bot ID from `getMe`. Telegram may report no username, which is stored as an empty string. Existing clients can still supply `username` and `telegram_id`; the next successful sync verifies these fields against Telegram. Omitting them on a partial update preserves the current values. List search covers the local label, Telegram display name, username, Telegram ID, and token environment variable name. List and detail requests read the saved profile from the database.

`token_env_var` is an optional uppercase environment variable name for legacy configurations. New bots can leave it `null`. The stored token takes precedence. The environment variable supplies a fallback when there is no stored token, including after clearing it. An encrypted token that cannot be decrypted prevents use of that credential and its fallback.

Responses include a boolean `credential_configured` indicating whether a token is available for polling, and `credential_source` with `stored`, `environment`, or `null`. A stored token that cannot be decrypted reports `stored` with `credential_configured=false`. Responses also include read-only `button_count`, `clone_count`, and `cloned_from`.

The bot replaces these placeholders when it renders `welcome_message`.

| Placeholder | Value |
| --- | --- |
| `{first_name}` | The user's Telegram first name, falling back to their username and then their user ID. |
| `{last_name}` | The user's Telegram last name. Empty when unset. |
| `{username}` | The user's Telegram username without `@`. Empty when unset. |
| `{user_id}` | The user's numeric Telegram ID. |
| `{group_title}` | The current group's name. Empty in private chats. |
| `{group_id}` | The current Telegram chat ID, including the private chat ID when used in a private chat. |

For example, `欢迎{first_name}加入{group_title}！` can render as `欢迎小明加入读书群！`. Only the six exact placeholders above are expanded. Double braces `{{` and `}}` produce literal braces. Unknown names, attribute or index access, conversions, format specifications and malformed braces cause the entire template to be sent as written. Substituted text is never expanded again.

A generated clone name reserves room for the suffix ` 副本` within the 128-character limit. The same rule applies to a confirmed private clone. A caller-supplied name exceeding the limit returns `400`.

The clone endpoint requires `clone_enabled=true` and copies the welcome configuration, both visibility flags, and buttons into a new disabled bot. The clone starts with no Telegram ID, username, or stored token. A unique legacy token environment variable name is generated unless one is supplied. Use the bot edit endpoint to save a separate token. The optional `billing_plan` field is reserved for future paid cloning. The response includes `billing.status=reserved` and `billing.provider=billing-not-configured`.

Button writable fields are `bot`, `text`, `url`, `module`, `placement`, `row`, `position`, and `enabled`. Use a URL with `module=""` for a link button. Use `module="tron_monitor"`, `"profile"`, `"shop"`, `"welcome"`, or `"clone"` with `url=""` for a Telegram module button. Creating a button with a URL and omitting `module` preserves the legacy contract. On `PATCH`, switching between a link and a module requires setting the new destination and clearing the previous one. Responses include both destination fields. The bot list supports filtering by `enabled`. The button list supports filtering by `bot`, `enabled`, and `placement`. Deleting a bot with protected commerce records returns `409`. It can be disabled through the usual edit endpoint.

`placement` accepts `inline` (消息按钮) and `keyboard` (底部键盘). Responses include the read-only `placement_label`. Existing buttons and create requests that omit `placement` use `inline`. Updates that omit it retain the saved placement, and cloning copies it. Each bot and placement has its own row and column coordinates. Enabled keyboard labels must be unique within a bot. Keyboard labels cannot start with `/`. Conflicting positions or enabled labels return a field-level `400`. A concurrent edit to the same configuration during a save returns `409` so the caller can reload before retrying.

For `PATCH`, `PUT` and `DELETE /api/bot-buttons/{id}/`, use both query parameters `bot` (the original bot ID) and `expected_updated_at` (the URL-encoded `updated_at` value from the original list or detail response, including its timezone and full fractional precision). Pass the timestamp string directly to the query encoder. Converting through JavaScript Date loses microseconds. For an intentional move the request body contains the destination `bot`. The text editor sends only `text` in the body.

Invalid, empty or repeated conditions return `400`. Removal or a change of owner returns `404`. A stale version under the original owner returns `409`. The database compares the owner and version again at write time, including before deletion. Old clients may omit either condition and forgo that check against the original page. Vben sends both, preserves an edit draft on conflict and asks the operator to refresh. After a non-first list page returns `404`, it retries page one once with the same search and bot.

Vben edits to bot configuration, TRON address labels and enablement, and runtime settings send only changed fields. Omitted credentials keep their existing values. An explicit replacement, append or clear uses the existing credential contract. Concurrent changes to the same field in those forms still use the last successful write.

Enabled inline buttons accompany `/start`, the first private welcome, and new-member welcomes. Bottom keyboards accompany `/start` and the first welcome in private chat. When both placements are enabled, the second message carries the bottom keyboard. A reply keyboard sends its exact label as private message text. A link key makes the bot reply with the URL. An active module key runs the same action as its inline equivalent. When all keyboard keys are disabled or deleted, later welcomes omit the keyboard. Telegram clients may retain an earlier keyboard display, and former labels follow ordinary private message routing. [Telegram Bot API reply keyboards](https://core.telegram.org/bots/api#replykeyboardmarkup)

Once the poller refreshes its bot configuration, `reply_keyboard_visible=false` places a keyboard removal request in the next private `/start` or welcome reply. `inline_buttons_visible=false` omits configured message buttons on subsequent replies and blocks new module actions from older menu buttons. An interaction already started inside a module can finish. Replays of updates with saved pending replies keep their original payload. Previously sent Telegram messages are left in the chat. [Telegram Bot API keyboard removal](https://core.telegram.org/bots/api#replykeyboardremove)

Module buttons dispatch inside Telegram. The worker checks the current bot, button and module before each operation. Welcome renders the configured template for the clicker when welcomes are enabled. In private chat, the address monitoring module sends a single message with six inline entries, ordered as 转账监听, 资源监听, gram地址监听, 888价格监听, 监听阈值设置, and 地址管理. The first two entries accept a TRON address and enable the chosen mode. Threshold settings and address management list only the requesting user's subscriptions for the current bot identity. They support setting each metric separately, pausing and resuming each mode, and deleting an address subscription after confirmation. The gram and 888 entries display their input prompts. The existing `/monitor <address>` command returns the saved public balances and timestamp for the exact monitored address. Cloning requires a private chat, an enabled clone button, `clone_enabled=true`, and the clicker's confirmation. It copies the template into a disabled bot without credentials. The database keeps one active clone record per source and requester.

An owner can save at most 10 distinct addresses per bot identity. Paused addresses count toward this limit. A repeated enrollment keeps the other mode and existing thresholds. Each of the four thresholds defaults to 1. TRX and USDT thresholds are positive amounts with at most six fractional digits. Energy and bandwidth thresholds are nonnegative integers, and 0 means any nonzero change. Draft input expires after 10 minutes. A new menu action replaces the draft, and `/cancel` and `/start` clear it. Subscription configuration and pending Telegram notifications are kept server-side.

Address management accepts a private remark of up to 80 characters. Send `-` in its input prompt to clear it. The delivery worker reads the current remark before sending a private transfer or resource notice. Address management also sets transfer notices to both directions (default) or incoming only. The scanner applies this filter when creating new notices. A transfer to and from the same monitored address still produces at most one notice per subscription and selected source event. Direction changes leave already queued notices eligible for delivery under their existing state.

The `profile` and `shop` modules use the configured placement and visibility rules in private chat. The profile shows the Telegram user ID, public username, saved subscription count including paused subscriptions, both shop balances and order count. User records are scoped to the local bot, the verified Telegram bot identity and the current user.

Dashboard-managed snapshots are available under the existing private `/monitor` command rules. Self-service snapshots are available to an owner of that address subscription on the current Telegram bot identity.

The button and member pages search bot and group options through the paginated collection endpoints. A URL-selected bot or group uses its detail endpoint, so it can resolve beyond the first options page. An invalid or missing record leaves that filter unresolved until the operator changes it. The button editor saves to the bot verified for that form.

The management page's Start and Stop buttons write `enabled` on `PATCH /api/bots/{id}/`. The saved `enabled` value is the polling supervisor's source of truth at startup and during configuration refresh. Omitting `enabled` keeps the saved value on update. Supervisor shutdown stops workers and preserves the saved value for the next launch.

The response confirms the saved configuration. After committing an update that includes `enabled`, Django logs `bot.enabled_saved` at INFO with the local bot ID and saved setting. A running `run_bot` applies the configuration on its next check, confirms token availability, and reports the polling lifecycle separately.

## Private Telegram Shop

The shop lists enabled products for the current local bot. An order quote binds the product, currency, unit price and quantity to the requesting user and Telegram bot identity for 10 minutes. Confirmation rechecks the current price and available stock and balance. Order creation, inventory reduction and the balance debit commit together. Repeated confirmation of a quote returns the original order during its validity window. Orders keep the product name and price at checkout and can be marked delivered by a Django superuser. Prices and balances use integer smallest units with six decimal places for both supported currencies.

With an enabled shop and receiving address, `/shop_recharge <64-character hexadecimal TXID>` registers the user's claim. The request keeps the receiving address configured at submission. The same user and identity can submit the same TXID again to recover the existing request. A Django superuser approves or rejects claims in the authenticated, CSRF-protected admin. Approval requires explicit verification of actual receipt and claimant ownership. The selected scanner event must match the receiving address and use native TRX or the standard mainnet TRC20 USDT contract. Its normalized transaction ID and event index identify the credit across all accounts. A successful review saves the ledger credit, balance, reviewer and time atomically. The scanner continues to produce read-only observations, and balances change through ledger operations in the shop domain.

`scan_tron_blocks` matches inbound receipts against enabled ShopReceivingAddress records separately from ordinary address subscriptions. The shop route stores positive native TRX or standard mainnet TRC20 USDT transfers whose destination matches, and identifies each event by transaction hash and contract index. Disabling or replacing a receiving address closes or changes new claims. Existing pending claims keep matching their original address together with their normalized transaction hash. The observed receipt is available in the Django approval form for manual review. Observation alone leaves the claim pending. With durable Redis configured, the form reads the transaction's indexed events from Redis. For historical Redis events created before transaction indexing, the reviewer can enter the verified contract index for an exact lookup. If Redis is unavailable, the claim stays pending. An installation without a durable Redis connection can review its legacy SQL archive.

## Private Telegram Support

- `GET /api/private-support/session/` returns `authenticated`, `local_access`, and a `csrf_token`. `authenticated` reflects an active Django superuser session. `local_access` indicates that the Django development server allows support settings over the loopback connection without a session. The launcher enables this mode when both Django and Vite bind to loopback. Django also requires debug mode, a loopback peer and host, and no proxy forwarding headers.
- `POST /api/private-support/session/` accepts a Django `username` and `password` and returns the new session status and CSRF token. `DELETE` signs out. All writes require same-origin CSRF validation, including local development writes.
- The Django session remains active after closing the support dialog. Vben includes the current `csrftoken` cookie value as `X-CSRFToken` on same-origin requests to the existing Bot API, so operations such as starting and editing a bot continue to pass Django's session CSRF check.
- `GET /api/private-support/bots/{id}/settings/` returns `{telegram_bot_id, admin_chat_ids}`. The ID reflects the currently configured token and is a decimal string, or `null` if no valid token identity is configured. The response shows an empty list when the saved recipients belong to a different identity. `PUT` sends the same fields and replaces the list for the `telegram_bot_id` read by the client. It returns `409` if the token identity has since changed. Recipient values are positive Telegram private chat IDs supplied as decimal strings. An empty list disables support forwarding and can be saved with a `null` identity. A nonempty list requires a valid token identity. Both requests require a superuser session or `local_access` on the current request.

Admin lists are scoped to the configured local bot and Telegram bot identity. The sender verifies the identity through Telegram before delivery. A token rotation for the same bot preserves access. Administrators must open a private chat with the bot before it can deliver user messages to them.

In a private chat, commands, support administrator replies, and active TRON subscription inputs retain priority. With `reply_keyboard_visible=true`, exact matches for enabled bottom keyboard labels are processed before the address lookup and support fallback. A standalone valid TRON address requests real-time public account details. The `/monitor` command reads saved snapshots. Remaining supported text and media enter the support queue. Groups, supergroups and channels retain their existing handlers. Support forwards use Telegram message copies and store the returned message IDs. A configured administrator can quote the header or copy, or open a 10-minute reply draft. Reply links expire after seven days. Neither message copy nor address lookup changes TRON subscriptions or snapshots.

Run `python manage.py process_private_messages` for the separate support and lookup lanes. It requires `ENABLE_TELEGRAM_NETWORK=1`, supports a bounded `--once` pass, and uses `ENABLE_TRON_NETWORK=1` with the existing TRONGrid configuration for live queries. Confirmed progress is persisted per inbound receipt and destination. The worker clears the task payload at completion. It prunes completed task records after seven days once the related tasks and reply links no longer need them. The worker rechecks identity and admin authorization when reserving an outbound request, respects rate limits, and bounds retries on transient errors. A request already reserved can finish after a configuration change. Unknown Telegram send outcomes may produce a duplicate on retry. Managed Docker starts the worker when the image includes the updated supervisor, the Telegram network flag is enabled, and the selected release provides the command.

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

Writable fields are `address`, `label`, and `enabled`. `address` must be a valid TRON Base58Check address. Balance, USDT balance, latest transaction, status, error, and check timestamps are monitor-owned read-only fields. `usdt_balance_sun` stores TRC20 USDT in its 6-decimal smallest unit. The `check` action performs one read-only account snapshot and requires `ENABLE_TRON_NETWORK=1`, a configured key and initialized persistent Redis.

Django Admin exposes the monitoring fields as read-only. Admin and API edits re-read the locked address before applying management changes. A new address value resets the snapshot and generation scope and deletes old subscriptions. Re-enabling an address restarts each active subscription mode at the time of resumption, so earlier pending notices are cancelled at delivery.

Checks and scheduled polls share a snapshot writer. A completed check whose start time precedes a stored check returns the stored, newer snapshot. The SQL database holds address and balance snapshots. Redis holds the resource baseline used for alerts, and the block scanner records permission changes there. A changed address value or a deleted address during a manual check returns `409`. Provider failures return `502` with a generic response and save a sanitized error type or HTTP status when the check is still current. The TRONGrid provider validates the account, recent transaction and resource responses before saving a snapshot. USDT balances require an exact, case-sensitive match for the configured Base58 contract address. Multiple entries for the configured contract invalidate the snapshot, even if the first balance is zero. A valid empty account and empty transaction history are supported. A resource response may be an empty object. If a top-level `code` is present, only `0`, `200`, their decimal strings and `SUCCESS` are accepted. A failure code alone, such as `SERVER_BUSY`, rejects the response even without an error message. The provider accepts both arrays of unique `{key, value}` entries and legacy objects for `assetNetLimit` and `assetNetUsed`, including empty arrays. Both forms produce the same asset ID to integer mapping. An error payload or invalid snapshot value preserves the previous balances, transaction, permissions, resource sample and Redis baseline. Only the check status, error and check timestamps change. For resource snapshots an initialized persistent Redis store is required before contacting the provider. Missing, uninitialized or unavailable storage and failed Redis writes return `503` for a manual check.

Existing addresses and addresses created through this API are managed by the dashboard. Self-service addresses share the same address record and enter scheduled collection while at least one subscription mode is active. The dashboard's `enabled` field gates collection and notification delivery. Disabling an address preserves subscriptions. The delivery worker cancels stale notices when it next checks them.

Filters: `enabled`, `status`. Search fields: `address`, `label`. Ordering fields: `created_at`, `updated_at`, `last_checked_at`, `balance_sun`.

## TRON Alerts

`GET /api/tron/alerts/` is a read-only paginated alert feed. Generic `POST`, `PUT`, `PATCH`, and `DELETE` are not available. Each result includes `address`, `address_value`, `address_label`, `alert_type`, optional `block_number`/`block_timestamp`/`tx_id`, `event_index`, `previous_value`, `current_value`, and `created_at`.

Alert types:

- `resource_changed`: A manual check or `monitor_tron` stores the first Energy/Bandwidth sample as a silent baseline, then records changes with before/after values. Resource subscriptions are read before the Redis callback, and eligibility is evaluated against the current Redis baseline during each attempt. The Redis resource baseline, alert and its pending notices commit together before the SQL account snapshot is refreshed. Reapplying the sample after a SQL write failure preserves the existing alert and notices.
- `authorization_changed`: `scan_tron_blocks` records a successful standard TRC20 `approve(address,uint256)` call made by a monitored owner address. `current_value.amount_raw` is the token contract's unscaled integer encoded as a decimal string, so JavaScript clients do not lose `uint256` precision.
- `permission_changed`: `scan_tron_blocks` records a successful `AccountPermissionUpdateContract` for a monitored address and stores normalized owner, witness, active, threshold, key, weight, and operations data.

Filters: `alert_type`, numeric `address`, and `block_number`. Search covers transaction ID, monitored address, and label. Ordering fields: `created_at`, `block_number`.

Alerts are persisted and displayed in the TRON address management page. Enabled private resource subscriptions receive one Telegram notice per snapshot when the absolute change in available Energy or Bandwidth reaches the configured threshold. The first valid sample after enabling a resource subscription establishes its baseline. Transfer subscriptions receive threshold-matched TRX and direct TRC20 USDT transfer notices for events observed by the scanner after enrollment. Detection is read-only and never signs or submits a chain transaction.

## TRON Redis Storage

Set `TRON_REDIS_URL` for the durable store. An omitted value uses `REDIS_URL`. Use a private Redis instance with disk persistence and a `noeviction` policy. `TRON_REDIS_PREFIX` is unique per database. Its default is derived from the absolute SQLite path or the MySQL server address, port and schema. Preserve the same explicit prefix when moving the configuration database to another engine or endpoint. [Redis persistence](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)

Stop legacy TRON workers before running `python manage.py import_tron_redis`. The command copies the saved cursor, event and alert IDs, notice states and leases, and permission history from the configured SQL database into one initialized namespace. It supports a new empty database and repeating the command preserves existing Redis state. The SQL tables remain available as source archives. Recovering a lost Redis namespace requires its backup. Importing the old SQL archive into an empty namespace recovers only the data available at cutover.

Durable keys are under `<TRON_REDIS_PREFIX>:tron:v1`. Record collections use Redis hashes (`records:<collection>`), numeric identities use the `sequences` hash, and notification readiness uses the `notifications:due` sorted set. The scan and legacy import populate `records:events_by_tx` for merchant lookup, keyed by lowercase transaction hash with a list of existing event IDs. That index commits with its source event and uses the same retention as the event history. These keys have no TTL. Each block's ordinary monitored addresses, shop matches and transfer subscriptions are read from SQL before the optimistic Redis transaction begins. Redis retries for that block reuse the snapshot, and the sender checks the current subscription before delivery. The revision check commits the block's records, permission changes, ID allocation, notification index and cursor together. The notification index encodes the numeric subscription ID, kind (`transfer` or `resource`) and numeric source ID as colon-delimited fields. If the Redis connection or readiness check fails, workers leave TRON writes pending, report a sanitized failure, and resume from the saved Redis cursor or notification lease when storage is available. [Redis transactions](https://redis.io/docs/latest/develop/using-commands/transactions/)

The scanner and SQL import use lowercase keys only for 64-character hexadecimal transaction IDs. The source record keeps the original spelling. The contract index distinguishes individual events. Alert keys additionally include the monitored address ID and alert type. A receipt with conflicting source IDs for the same contract or an inconsistent event pointer cannot be approved.

Run `python manage.py repair_tron_indexes` on an initialized namespace to preview missing entries, conflicting sources or pointers and pending recharge requests without matching observations. Pause writers and approvals and back up SQL and Redis together before using `--apply`. Complete this check before replaying old mixed-case alerts or reviewing mixed-case events that predate `events_by_tx`. Exact, uppercase and lowercase keys remain readable, and the transaction index can locate other spellings. An arbitrary old mixed-case key cannot always be located by exact lookup alone.

The command scans source hashes with `HSCAN` and retains grouped IDs in memory across pages. It rechecks up to 100 groups per Redis transaction. The command validates event identities and receipt fields even when no recharge request is pending. If any source for a transaction is malformed, preview and apply both report the issue and skip all event index changes for that transaction. If an alert has a mismatched record ID but its index key can be determined, the entire alert key is skipped. Every retry revalidates the sources before writing. Only missing `event_index`, `alert_index` and `events_by_tx` entries are added. Existing aliases and all event IDs are preserved. Ambiguous sources are reported without choosing a unique pointer. Review unresolved IDs manually. Rerun after an interruption to complete remaining batches. This operation never replays blocks, edits source records, moves the cursor, changes a lease, sends notices or credits balances.

Events and alerts retain their existing API fields, numeric IDs, filters, and pagination. With the Redis store configured, both APIs return `503` if it cannot be read. A deployment without a Redis configuration can consult legacy SQL history in read-only mode. Exact filtered totals currently read the full Redis collection, so list cost grows with history size.

Run `python manage.py prune_tron_notifications --days 30` manually against an initialized namespace after taking a Redis backup. The command accepts a positive number of days and defaults to 30. It removes sent, failed, or cancelled notices with no lease, an intact deduplication entry, and a finish time strictly before the cutoff. It removes the corresponding `records:notifications` hash field and any matching `notifications:due` member in the same transaction. The `records:notification_index` field remains a permanent replay guard and may refer to a pruned notice ID. The command also removes `records:notification_bot_retry` fields that expired by the time the run started. Existing SQL backoff values still apply. Pending notices, events, alerts, and shop transaction evidence retain their existing lifetimes.

Cleanup checks current state in each Redis transaction, including when a concurrent write causes a retry. A failed run may leave earlier batches committed and can be rerun safely. Use the matching Redis backup to recover pruned history. Running the command requires no Telegram or TRON network access.

## Runtime Boundaries

`GET /api/tron/events/` provides a read-only paginated view of scanner events. It supports `currency`, `block_number`, `from_address`, `to_address`, and search by transaction/address.

Running `python manage.py run_bot` directly requires `ENABLE_TELEGRAM_NETWORK=1`, including with `--once` and `--bot-id`. In continuous mode it checks bot configuration about every two seconds, runs eligible bots concurrently and waits when none are eligible. It applies enable, disable and token changes per bot. An in-flight request or update handler may finish before the worker exits, and a replacement worker waits for the previous one to exit. Use repeatable `--bot-id ID` to limit the managed bots. In `--once` mode the command reads a single configuration snapshot, requires at least one enabled bot with a usable token and fetches one batch per eligible bot. Polling persists the public user/group identity from updates, tracks first interaction per bot, records speaking membership per bot, supports `/start`, `/id`, and `/chatid`, welcomes a first private interaction, and welcomes new group members.

The first word of a command determines its verb and optional `@username`. Arguments such as `/start referral` are separate. Matching is case-insensitive and uses the latest successful `getMe` result in continuous mode, even before profile persistence. Single-batch polling uses the saved username. With no known username the legacy behavior accepts addressed commands. Commands addressed to a different known bot still count toward public activity and receipts but skip replies, welcome eligibility changes and draft handling. Keyboard labels keep exact text matching.

Migration `0026` marks existing bot-user relationships as already seen in private, including relationships previously observed only in groups. New relationships track the first valid private message for each bot independently. A group interaction leaves this flag unchanged. A private command or first contact while welcome is disabled consumes the flag. Explicit `/start` still follows the bot's welcome settings. A sender listed among new members is counted once and still receives the group welcome. Service updates do not create speaking membership.

Message effects and pending replies commit together. A database receipt covers the local bot, Telegram bot identity and update ID for 48 hours. A reply is removed from pending state when Telegram confirms delivery or explicitly rejects it with HTTP/API `400` or `403`. Other failures leave the reply pending, hold the polling offset at the unprocessed update, and allow the worker to resume the unsent portion after retry or restart. A timeout or crash after Telegram accepts a reply can cause that reply to be sent again. Retries use the saved reply and its existing callback identifiers. Reconfirming the same shop quote by clicking either reply uses the same order idempotency key. Receipt cleanup runs when the bot receives updates again. Completed receipts contain no chat payload.

The poller subscribes to message and callback query updates. Module callbacks share the update receipt and pending reply mechanism. The worker acknowledges recognized clicks separately. A failed acknowledgement leaves the committed operation and pending reply available for normal delivery. Group clicks for private modules return a private-chat prompt without querying monitoring data or creating a clone.

After migrations, `python3 run.py` starts a continuous polling supervisor alongside Django and Vite if both Web services bind to loopback IP addresses. It resumes polling bots with `enabled=true` and a usable token, including existing enabled records. Disabled bots are skipped before a Telegram transport is created. The supervisor waits when no bot qualifies. If either binding is non-loopback, supply `--with-bot` to start the same supervisor.

The launcher uses a host-local Unix process lock keyed by the absolute SQLite path or the MySQL endpoint and schema. A second launcher on the same host using the same database logs the contention once and waits to take over when the current holder exits. A direct `run_bot` invocation runs outside that lock. Use one launch method for a given database.

Each continuous poller obtains its public bot identity with `getMe` and logs successful startup at INFO after its first successful `getUpdates` response, including an empty batch. That line shows the bot's database ID, Telegram display name, username when available, and Telegram bot ID. The public bot ID identifies the update stream for deduplication. Failed identity queries or polls are retried with the existing delay. This startup check applies to continuous mode.

Continuous pollers also refresh the saved profile about every five minutes between polls. If a refresh fails, the worker retains the last saved profile and retries separately from message polling. A response for a removed or stopped bot or for an old token is discarded. If another row already owns the returned Telegram ID, both rows keep their current profile and the worker records a limited warning. Profile sync keeps the local label and configuration timestamp. Stopped bots keep the last saved profile, and single-batch polling does not fetch a profile.

The transport can derive the public bot ID from a valid numeric token prefix for single-batch polling. A successfully validated `getMe` response updates that ID on the transport. Every successful `getUpdates` request acknowledges the offset it was sent, including when the batch is empty. The poller then clears the acknowledged offset and advances it for each successfully handled update in the new batch.

The default informational output includes stop requests, completed worker stops, and a timestamped message-processing line with the bot's database ID, any registered command, delivery count and duration. In structured mode this line uses the event identifier `bot.message_processed`. The Chinese summary identifies the chat type, public sender name, username and Telegram user ID when available, and the command, message type or recognized button. Messages sent as a chat use that sender's display name in place of the anonymous user. Logs omit credentials, message bodies, media identifiers, callback payloads and chat IDs. With the launcher, this output shares the Django and Vite console. Add `--debug`, or use `--verbosity 2` with `run_bot`, for polling and batch timing, including empty results.

`python manage.py monitor_tron` requires `ENABLE_TRON_NETWORK=1`. Each pass reads `tron_monitor_enabled`, `tron_poll_interval`, `tron_api_url` and the effective database or environment keys. The current client retains key rotation and rate limits while its configuration is unchanged. The continuous command waits at the current interval while disabled or missing keys and resumes when configured. A pass already in progress can finish. Eligible addresses require initialized Redis for resource sampling. A storage failure stops that batch and the continuous command waits for the next pass. With `--once`, disabled monitoring, missing keys or a global storage failure result in a command error. Individual provider failures remain isolated per address.

`python manage.py scan_tron_blocks` is an independent read-only scanner. It requires `ENABLE_TRON_NETWORK=1`, the same API key configuration, and initialized Redis. Only transactions with an explicit all-`SUCCESS` result are parsed. It stores matching TRX/TRC20 USDT transfers and successful standard TRC20 approvals or account-permission updates for enabled addresses. Transfers are idempotent by `tx_id` and `event_index`. Chain alerts are idempotent by monitored address, alert type, `tx_id`, and `event_index`. The default TRC20 USDT contract is `TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t`, and `TRON_USDT_CONTRACT` overrides it for ordinary monitoring. Shop receipt matching always uses the standard mainnet contract and native TRX. A transfer matching both paths produces a single event. Each subscription can enqueue at most one notice for the same source event. The scanner performs no signing, transfer, payment or authorization execution.

The scanner inspects each contract in transaction order and uses its original index. Invalid transaction or contract fields are ignored at the smallest affected boundary. An invalid block envelope or a block write failure holds the cursor for retry. The block result's `matched` count includes transfers matched through either ordinary address monitoring or shop receipt collection. Only the subscription route enqueues Telegram transfer notices.

Continuous scanning recycles obsolete database connections between passes. The local launcher retries database failures after 15 seconds without resetting the startup skip decision or the saved cursor. Each continuous pass reads the chain tip and selects at most one eligible height from the saved Redis cursor. `--confirmations N` subtracts `N` blocks from the sampled height to determine eligibility and defaults to zero. The scanner polls the chain tip again immediately after a successful block commit. It waits three seconds when a pass finishes without a commit, including when another worker advances the cursor during a fetch. An uninitialized cursor saves the first scan target before fetching that block, so retries use the same start.

At startup, the continuous command counts pending eligible heights as the sampled tip minus the confirmation depth minus the saved `next_block`, plus one. If the count exceeds 50, the scanner fetches the latest eligible block and skips the pending heights below it. The block's events and the cursor advance commit together in Redis after verifying that the saved cursor still matches the one sampled for the skip. Failed fetches, invalid blocks, and confirmed write failures leave the saved cursor in place. If the Redis commit outcome is unknown, that process consumes its startup skip opportunity and resumes from the persisted cursor. Counts of 50 or fewer and backlogs that arise after startup catch up from the cursor one block at a time. `--once` always follows the saved cursor. Skipped heights are not backfilled for subscription notices or shop receipt observations.

The scanner fetches each height separately with `POST /wallet/getblockbynum` and commits events and the Redis cursor atomically in height order. `--once` keeps its initial scan target fixed. An explicit `--batch-size` limits the number of commits for that invocation. `--fetch-workers` applies to `--once` and accepts integers from 1 to 4, with a default of 4. On a fetch or commit failure or during shutdown, the scanner discards uncommitted prefetch results and resumes from the persisted next height on its next pass.

Zero-confirmation scans can observe blocks before they are solidified and do not reconcile chain reorganizations. Shop receipt observations remain subject to manual verification and approval. On a rate limit, the continuous scanner retains the client and waits until it can resume from the saved cursor. `--once` reports a command error.

The local launcher starts a continuous scanner when `ENABLE_TRON_NETWORK=1`. A missing API key or other scan failure prompts a retry with fresh configuration after 15 seconds. On a scan failure, previously committed blocks remain complete and the cursor identifies the next block for retry. The child releases its per-database process lock on shutdown. Use a single continuous launch method for a given SQLite database. The managed Docker supervisor also starts the scanner when its TRON network flag is enabled and retries worker exits. When the flag is unset or has a value other than `1`, both startup paths report why scanning was skipped and how to enable it. This startup diagnostic is always visible in the console, including when routine scan logging is disabled. The local launcher and worker commands default to Chinese console labels. Set `BOT_RUNTIME_LOG_FORMAT=structured` in the process environment to display structured event identifiers and fields, including `tron.scan_disabled`.

With the updated managed supervisor, only the first scanner process started for a worker group can apply the startup skip. Automatic scanner restarts in that group resume from the persisted cursor. [Managed deployment](managed-deployment.md)

With `REDIS_URL` configured, the local launcher warms the address cache after migrations. The managed Docker supervisor warms it before starting background workers when the selected release provides `warm_tron_address_cache`. The warmup command replaces the snapshot even when the list is empty and can run independently of the TRON network flag. The `tron_addresses` cache alias stores a JSON array of Base58 address strings for 60 seconds at `<prefix>:1:tron:monitored-addresses`. It includes enabled addresses that are managed by an administrator or have an active transfer or resource subscription. Each database should use its own `REDIS_CACHE_KEY_PREFIX`. Redis uses 250 ms connection and socket timeouts.

The continuous scanner checks for the address cache key before each pass and rebuilds it on a miss. The eligibility check always uses current SQL address and subscription configuration. Cache failures do not affect the separately configured durable store.

`python manage.py deliver_tron_notifications` requires `ENABLE_TELEGRAM_NETWORK=1` and initialized Redis. It supports a bounded `--once` pass, verifies the bot identity, and claims due Redis notices with a 90-second lease. Before delivery it rechecks the current SQL subscription and address. A stopped bot keeps notices pending. A paused subscription or disabled address cancels notices when the worker rechecks them. Telegram `400/403` ends delivery of the notice. `401` delays that bot for 300 seconds, and `429` uses `retry_after`. Bot backoff and notification state are updated in Redis. Concurrent identity failures for a current token merge the latest deadline after the lease and subscription are rechecked. A shorter response cannot end a longer delay or consume a retry attempt. Timeouts and server failures use bounded backoff with up to five attempts. A timeout or crash after Telegram accepts the message can cause a duplicate on retry. Managed Docker images containing the updated supervisor start the sender when the Telegram network flag is enabled and the selected release provides the command.

The worker reserves an attempt before sending. A confirmed bot-wide throttle or credential rejection restores that attempt to the notice's budget. After committing a failure state for the current lease, the command logs the local bot and notice IDs, the outcome, the exception type and any known HTTP status. Identity lookup failures use `tron.delivery_identity_failed` and send failures use `tron.delivery_send_failed`. Repeated identity failures and send retry warnings are rate-limited.

The scan and delivery commands surface fixed Redis diagnostics for connection configuration, service availability, permissions, initialization and unconfirmed commits. They omit connection URIs and raw error text. If the Redis connection drops at commit and the revision cannot be checked, the worker reports an unconfirmed commit. It resumes from persisted state on the next pass.
