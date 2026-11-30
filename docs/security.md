# Security

What Atom protects by default, and what a deployment must still do. Each line links to the doc that owns the detail.

## Responses

- Every response: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-XSS-Protection: 0`; `Strict-Transport-Security: max-age=31536000` when `config_is_prod`.
- Pages (`/`, `/page/<name>`) also get `config_page_csp` (own scripts, styles and connections, no framing), sent as `Content-Security-Policy-Report-Only` while `config_is_page_csp_report_only` is true (default); set it false to enforce.
- CORS sends no credentials unless `config_is_cors_allow_credentials` (default false); Atom's tokens travel in the `Authorization` header.
- Errors: a plain `Exception` or `ValueError` (messages written for callers) is 400 with its text; an exception with a `status_code` keeps it; any other type is 500 `internal server error`, a timeout or lost connection 503, and the real message goes only to the server log and `log_api.error`. Credentials are scrubbed from logged query params and messages.

## Identity

- HS256 JWTs signed with `config_token_secret_key`; in production startup refuses a key under 32 bytes. Claims are `id`, `type`, `iat` and `config_users_token_column` only ([auth.md](auth.md#tokens)).
- Users, tokens, API keys and permissions live in `master` only ([database.md](database.md#master-holds-auth-other-databases-hold-data)).
- Passwords: Argon2id with `config_password_hash_profile` (`owasp` by default: 19 MiB, 2 passes; `strong`: 64 MiB, 3 passes, 4 lanes, for more cost to an attacker holding a copy of `users`), never stored or logged in clear; `password` is blocked on every read, `column=*` included.
- Login timing: an unknown user is checked against a dummy hash of the same cost, and `/auth/login-password` compares in constant time, so response time reveals no account. A wrong role or missing role is reported only after the right password.
- A password change (any path: route, script, SQL) sets `users.password_changed_at`; a refresh token issued before it gets 401.
- Optional per user: TOTP 2FA with AES-GCM-encrypted secrets and one-use codes ([auth-totp.md](auth-totp.md)); OIDC ID tokens checked for signature (asymmetric only), `aud`, `iss`, tenant, `exp` and `nonce` ([auth-oidc.md](auth-oidc.md)); API keys stored as sha256 only ([auth-api-key.md](auth-api-key.md)).

## Data access

- SQL values are always bound parameters (`$1`); identifiers pass a full-match check.
- Tables are closed unless listed in the tier's `control.tier` list of the request's database; a database without a schema is closed to every table route ([config.md](config.md#control)).
- `read_blocked` columns are kept out of projections, filters, groupby and distinct (`users.password`, `totp_secret`, `totp_recovery`, `api_key.key_hash`, `webhook.secret` for every tier); relation joins refuse them as keys.
- `write_blocked` columns and the audit columns (`created_*`, `updated_*`, `deleted_*`) are refused on create and update (400), admin routes and CSV import included; imports stamp the admin as `created_by_id` / `updated_by_id`.
- `users` is written only through the user routes ([auth.md](auth.md#managing-users)); nobody changes their own `role`, `permissions` or `deactivated_at`.
- Routes with `user_check_permission` admit only users holding the route id, admins included ([auth-permission.md](auth-permission.md)). Admin routes that write or grant check permission and deactivation against the database on each call (`realtime`) and are rate limited.
- `func_postgres_create(..., is_trusted=True)` skips checks for rows Atom builds itself; never with request data (a test fails on it in `router/` or `router_extend/`).
- Logs: `log_api`, `log_users_password`, `log_users_delete`, `script_run` and `otp` are in no `/public` or `/my` write list; `log_api` and `log_users_password` refuse `UPDATE`, `log_users_password` and `log_users_delete` refuse `DELETE`, and `TRUNCATE` is refused unless a database's `control.global` sets `"is_truncate_disabled": False`. The app's login owns the tables and could drop those triggers; for logs nobody can change, give the app a login that does not own them.
- The root user (`id` 1) cannot be deleted (trigger `trigger_protect_root_users`).

## Abuse limits

- `rate_limit` per route, keyed by user id or client IP. `inmemory` counts per process: with several workers or instances use `"mode": "redis"` ([redis.md](redis.md)). Public export, groupby and distinct are limited by default.
- Client IP: from a private (proxy) address, the last `X-Forwarded-For` entry; from a public address, the connection IP, so a forged header changes nothing.
- OTP send routes take only the recipient; the sender and text come from settings, and one email or mobile gets at most `config_otp_send_per_hour_max` codes an hour ([messaging.md](messaging.md#otp)).
- `?is_background` and `?is_disable_cache` work only on routes that opt in (400 elsewhere); at most `config_background_task_max` background tasks per worker (503).
- User blob routes reach only the containers in `config_blob_container_allowed` (default none: 403), and only keys under the user's `user_<id>/` prefix; uploads are size-checked before any is sent ([storage.md](storage.md)).
- Webhooks go only to public HTTPS addresses, checked at creation and before each delivery, connecting to the checked address; incoming calls can require an HMAC signature and timestamp ([webhook.md](webhook.md#incoming)).
- WebSocket entries in `config_api` take only `id` and `is_active`; `/my/message-socket` is off by default and, when on, takes the token as its first message ([messaging.md](messaging.md)).

## SQL tools

- `/admin/postgres-query-runner-write` ships inactive and is never re-enabled (AGENTS.md); it would run one `INSERT`, `UPDATE` (with `WHERE`) or `DELETE` (with `WHERE`), nothing else.
- Read runners use read-only transactions, statement timeouts and bounded results; ClickHouse reads run with `readonly=1` and a 30 s limit; MSSQL reads refuse batches and admin commands. Keyword checks are not an authorization boundary: give read connections a database login with read grants only.
- PgWeb is off unless `config_is_pgweb_enabled`; it answers only a localhost connection with a localhost `Host` header and no proxy headers ([admin.md](admin.md)).

## Production checklist

- `.env`: `config_is_prod=true`, a random `config_token_secret_key` of 32+ bytes, a strong `config_root_user_password`; `config_signup_allowed_roles` only as needed; `config_login_password` only if the static password login is used.
- Turn off (`"is_active": False` in `config_extend.py`) the admin routes the app does not use, especially imports, the SQL write runners and the blob container and delete routes.
- Set `config_is_page_csp_report_only = False` once the pages show no CSP reports.
- With several workers: Redis for rate limits and user checks.
- Limit cloud credentials to the app's own buckets and containers; Atom does no malware or content-type check on files, and an Azure direct-upload SAS does not enforce Atom's size limit.
- Sentry, when on, receives original exceptions: review its scrubbing and retention.
- Signed URLs already issued stay valid until they expire.
