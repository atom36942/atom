# Configuration
Every setting: how it is loaded, every `config.py` key by its section, `config_api`, the schema format (`config_postgres_schema_<name>`), option lists, labels, `/info` and row cleanup.

## Loading
Every `config_*` is read once at startup, in this order; a later one wins. `func_config_read()` (`function/config.py`) does the merge for the app and for scripts; the app's values are `app_state.config_<name>`.

| Order | Where | For |
|---|---|---|
| 1 | `config.py` | Atom's defaults (`import config` gives only these) |
| 2 | `config_extend.py` | the project's defaults and structure (tables, routes); in Git, never touched by sync ([extend.md](extend.md)) |
| 3 | `.env` (or the file `ATOM_ENV_FILE` names) | one machine's secrets, URLs and flags |
| 4 | environment variables | a server's settings (app settings, `docker run -e`, CI); `.env` never overwrites one already set |

- Type: a value takes the type of its code default. A `True`/`False` default reads `true`/`false` (also `1`/`0`, `yes`/`no`, `on`/`off`, `t`/`f`, `y`/`n`; anything else, empty included, stops startup); an int default needs an integer; a list or dict default needs JSON of that kind (anything else stops startup naming the key); a string stays text. A key with no default in code (a project's own; any `config_` name works) or a `None` default is guessed: a true/false word is a bool, digits an int, valid JSON a list or dict, else a string; but a name with the word `password`, `key`, `secret`, `token`, `dsn`, `url`, `username`, `user` or `number` (`config_kafka_password`, `config_webhook_secret_<name>`) always stays text, so a digit-only secret is never an int. Lists become tuples.
- `config_<db>_url_<name>` lines (`postgres`, `redis`, `mssql`, `clickhouse`) fill `config_<db>_url_dict`: one client per name, `master` the default ([database.md](database.md)).
- Environment and `.env` names match ignoring case (Windows); lowercase `config_*` is the canonical spelling and wins over another spelling of the same name.
- Only at startup: a changed `.env` or server setting applies after a restart. Startup validates the merged values and stops naming a bad one.
- A removed or renamed setting still set stops startup naming its replacement (`<old> was renamed in Atom 34.0.0 to <new>`).

### Local run
`ATOM_ENV_FILE=<path>/local.env venv/bin/python main.py` reads that file instead of `.env` (app and Atom's scripts), so none of `.env`'s real services is reachable; a name that is not a file stops startup. Three keys are enough: `config_postgres_url_master` of a throwaway local database (with `postgis`, `pg_trgm`, `btree_gin`), `config_root_user_password` and `config_token_secret_key` (random values); a feature that needs another service adds its own throwaway one. Startup creates the schema and `admin`. An AI agent keeps this in `~/.atom/<project>/` (AGENTS.md, Work). Variables already in the shell environment still win over the file: unset stray `config_*` variables first.

### Layout
`.env` holds secrets, URLs and machine flags, one `config_x=value` per line, no quotes, comments on their own lines (`docker --env-file` keeps quotes and inline comments in values). Values that are neither secret nor different per machine go in `config_extend.py`. Sections, in order:

```dotenv
# atom
config_postgres_url_master=postgresql://postgres:postgres@localhost:5432/postgres
config_root_user_password=your-strong-root-password
config_token_secret_key=your-secret-key-at-least-32-chars

# extend
config_is_invoice_reminder=true

# script.report_export
# config_postgres_url_master=postgresql://postgres:postgres@localhost:5432/postgres
# config_postgres_url_warehouse=postgresql://user:pass@host:5432/warehouse
```

- `# atom`: Atom's keys the backend uses. `# extend`: the project's keys the backend uses.
- `# script.<name>`: one per `script_extend/` script (file name without `.py`), every key it reads under the plain names, all commented out; uncomment the section where the script runs. Backend and scripts load the whole file and a repeated key takes the last value, so an active copy would change the backend's value, and an active `config_<db>_url_<name>` makes the backend open that pool.
- A script reads every setting through `config = func_config_read()`, then `config["config_x"]` (or `config.get(...)` for one that may be unset) ([backend.md](backend.md#scripts)).

## Settings
By `config.py` section. Keys whose name says it all (credentials, URLs, regions, hosts) are listed in one line; `None` means off until set.

### app
| Key | Default | Meaning |
|---|---|---|
| `config_is_prod` | `True` | FastAPI debug off; HSTS sent; startup refuses a `config_token_secret_key` under 32 bytes. Developer machines set `false` |
| `config_is_read_only` | `False` | Every Postgres pool opens with `default_transaction_read_only`, so any write fails; startup skips schema init, the root user sync and the buffer flushes, and `log_api` is not written |
| `config_is_tmp_reset` | `False` | Wipe `tmp/` at start; features delete their own `tmp/<feature>/` files |
| `config_uvicorn_workers` | `1` | Processes `python main.py` starts. Above 1: no `inmemory` cache, rate limit or user check, and `/my/message-socket` stays inactive (startup refuses); startup warns when workers × pools × pool size can pass Postgres `max_connections` |
| `config_uvicorn_timeout_keep_alive_sec` | `250` | Idle keep-alive seconds; behind a proxy it must exceed the proxy's idle timeout (else occasional 502s) |
| `config_is_uvicorn_access_log` | `False` | uvicorn's per-request line (costs 12-31% throughput; `log_api` already records requests). `python main.py` only |
| `config_is_fastapi_telemetry` | `False` | FastAPI's OpenTelemetry (exporters from `OTEL_*`); on only with a provider |
| `config_root_html_path` | `"static/home.html"` | The file served at `/` (the home page lists every page) |
| `config_is_home_atom_listed` | `True` | `false`: `/static-pages` (the home list) shows only `static_extend/` pages; Atom's still open at `/page/<name>` |
| `config_is_pgweb_enabled` | `False` | PgWeb at `/page/pgweb` (`POST /pgweb`), only for direct localhost requests ([admin.md](admin.md)) |
| `config_request_body_max_kb` | `10240` | Largest non-multipart body; bigger is 413 before it is read |
| `config_request_form_max_kb` | `102400` | Largest multipart upload, all parts (files go to disk past 1 MB); bigger is 413 |
| `config_page_csp` | `'self'` policy, `frame-ancestors 'none'` | The Content-Security-Policy sent with every page (`/`, `/page/<name>`); a page loading from another origin extends it |
| `config_is_page_csp_report_only` | `True` | Sent as `Content-Security-Policy-Report-Only` (the console names what it would block); `false` enforces it |
| `config_background_task_max` | `100` | `?is_background=true` tasks at once per worker; past it 503 |

### database
`config_postgres_url_dict`, `config_redis_url_dict`, `config_mssql_url_dict`, `config_clickhouse_url_dict` are filled from `config_<db>_url_<name>` lines, never set by hand. `config_mongodb_url` opens `client_mongodb`. Redis names `api_response` (response cache), `user_state` (role and status lookups), `ratelimiter` and `queue` are Atom's; any other name is a project connection in `client_redis_dict` ([redis.md](redis.md)).

### auth
| Key | Default | Meaning |
|---|---|---|
| `config_root_user_password` | `None` | Password of `admin` (id 1, role 1), set at each start; required for login |
| `config_password_hash_profile` | `"owasp"` | Argon2id cost of every password hash: `owasp` (19 MiB, 2 passes, 1 lane: OWASP's recommended minimum) or `strong` (64 MiB, 3 passes, 4 lanes: RFC 9106's low-memory profile). Each hash keeps its own cost, so changing it never breaks a login; a password gets the new cost when it is next set ([security.md](security.md)) |
| `config_is_root_user` | `True` | Create or reset `admin` at start, guard id 1 from delete, sync its admin permissions (master) |
| `config_is_users_password_log` | `True` | Trigger records every password change in `log_users_password` |
| `config_is_users_delete_log` | `True` | Trigger records soft deletes, restores and hard deletes in `log_users_delete`; the users-delete worker reads it, so `False` means deleted users' data is never cleaned |
| `config_users_token_column` | see [Users columns](#users-columns) | `users` columns in the token and the API-key user |
| `config_users_private_read_column` | see [Users columns](#users-columns) | `users` columns `/private/user-read` returns, filters and sorts |
| `config_users_update_alone_column` | `username`, `email`, `mobile`, `password` | Login identities, each changed alone in its own request |
| `config_token_secret_key` | `None` | JWT signing key, 32+ bytes in production: `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `config_access_token_expire_sec` | `604800` | Access token lifetime |
| `config_refresh_token_expire_sec` | `2592000` | Refresh token lifetime |
| `config_login_password` | `None` | The shared password of `/auth/login-password`; unset, the route refuses |
| `config_signup_allowed_roles` | `[]` | Roles public signup (and new OTP/OIDC users) may take; `[]` turns signup off; role 1 always refused ([auth.md](auth.md)) |
| `config_login_allowed_roles` | `["*"]` | Roles that may log in |
| `config_users_role_label` | `{1: "Admin"}` | Role labels (`/info` `int_mapping.master.users.role`); startup refuses one without `1` |
| `config_is_user_delete` | `False` | Allows `mode=hard` on the user delete routes (the database also needs `users` out of `control.row.delete_disabled`); `mode=soft` needs neither |
| `config_api_global_user_check_deleted`, `_deactivated` | `"token"` | The deleted and deactivated check on every route with a credential, as a [mode](#modes); `None`: only routes that set their own. A route's own key wins. Login and `/my/token-refresh` always refuse such users |
| `config_retention_day_user_soft_deleted` | `30` | Days before `script/worker_users_delete.py` purges a soft-deleted user's data (it purges at start, then hourly) |

### api_key
`config_api_key_max` (`20`): keys one user may hold. `config_api_key_cache_sec` (`60`): seconds a resolved key is reused per worker (a deleted key works at most this long; `0` reads the database every request) ([auth-api-key.md](auth-api-key.md)).

### otp
| Key | Default | Meaning |
|---|---|---|
| `config_otp_length` | `6` | Digits per code |
| `config_otp_expire_sec` | `600` | Code lifetime |
| `config_otp_static` | `None` | Test only: this code passes every OTP check (one email or mobile per call); never in production |
| `config_otp_attempt_max` | `5` | Guesses per code before it locks |
| `config_otp_send_per_hour_max` | `5` | Codes sent to one email or mobile per hour (counted in `otp`); more is 429 |
| `config_otp_email_sender` | `None` | Sender of `/public/otp-send-email`; unset, the route answers 500 "not configured" |
| `config_sns_otp_template` | `None` | The registered SMS of `/public/otp-send-mobile-sns-template`: `{"message": "... {otp} ...", "template_id", "entity_id", "sender_id"}`, all non-empty; startup refuses any other shape |
| `config_is_otp_require_users_update` | `False` | `/admin/user-update` needs `otp` for `email`/`mobile` (`/my/user-update` always does) |

### totp, oidc, profile
| Key | Default | Meaning |
|---|---|---|
| `config_totp_encryption_key` | `None` | Turns two-factor on: the 32+ character key that encrypts TOTP secrets ([auth-totp.md](auth-totp.md)) |
| `config_totp_issuer` | `None` | Name in the authenticator app (default: the master database name) |
| `config_is_totp_clear` | `True` | Trigger: clearing `totp_enabled_at` also clears `totp_secret`, `totp_last_step`, `totp_recovery` |
| `config_oidc_provider` | `{}` | Single sign-on, `{name: {issuer, client_id, jwks_uri?, tenants?, link_email?}}`; each adds column `oidc_<name>` ([auth-oidc.md](auth-oidc.md)) |
| `config_is_profile_update_last_active_at` | `True` | `/my/profile` sets `last_active_at` in the background, at most once per 5 minutes per user, never touching `updated_at` |
| `config_profile_metadata_sql` | `{}` | Extra lists in `/my/profile` `metadata`: `{"name": "SELECT ... WHERE user_id = $1"}` |

### cors
`config_cors_allow_origins` (`[]`), `config_cors_allow_origin_regex` (`None`), `config_cors_allow_methods`, `config_cors_allow_headers`, `config_cors_expose_headers` (`["*"]`), `config_is_cors_allow_credentials` (`False`: Atom's tokens travel in the `Authorization` header, not cookies).

### postgres
| Key | Default | Meaning |
|---|---|---|
| `config_is_postgres_schema_init` | `True` | Startup changes each database to match its schema. `False`: startup only compares and stops listing the differences; `venv/bin/python -m script.postgres_schema_plan --apply` runs them |
| `config_postgres_lock_timeout_sec` | `10` | Longest wait for a table lock during schema init; past it startup stops and changes nothing |
| `config_postgres_pool_min_size`, `config_postgres_pool_max_size` | `1`, `10` | Pool size per database; one database's own: `config_postgres_pool_max_size_<name>` (an unknown name stops startup). SQL Server: `config_mssql_pool_min_size_<name>` the same way |
| `config_postgres_query_timeout_sec` | `0` | Longest query on the app's pools (cancelled on the server too); `0` no limit. It also bounds schema init and exports |
| `config_buffer_rows_max` | `100000` | Rows each in-memory buffer holds during an outage (at least 1000); full: buffered creates get 503, `log_api` rows drop the oldest |
| `config_postgres_buffer_flush_auto_sec` | `60` | Buffer flush interval; one database's own: `config_postgres_buffer_flush_auto_sec_<name>` ([database.md](database.md)) |

### log_api
| Key | Default | Meaning |
|---|---|---|
| `config_is_log_api` | `True` | One `log_api` row per request of a `config_api` route (a route sets `"is_log_api": False` to skip). `false`: nothing written, Monitor says so, `/my/api-usage-read` answers 503 |
| `config_postgres_db_log_api` | `"master"` | Database of `log_api`: Atom places the table and its control entries in that database's schema (creating one if needed); startup stops on a name without a URL |
| `config_is_log_api_detail` | `False` | Debugging: also store the query string, headers and text bodies (JSON, XML, `text/*`); other bodies are only named. Secret header and query names are always masked. Rows grow large and hold user data: lower `log_api`'s retention while on |
| `config_log_api_detail_max_kb` | `64` | Most kept per body |
| `config_is_log_api_detail_mask` | `False` | Also mask password, token, OTP, secret and key fields inside bodies (about 2-5 ms per 64 KB, after the reply) |

### schedule
`config_schedule_timezone` (`UTC`) and `config_schedule_script_<script>`: `off`, `every 6h`, `daily 02:00`, `every 3d 02:00`, `weekly sun 02:00`, `monthly 1 02:00`; anything else stops startup. Atom's: `config_schedule_script_postgres_cleanup` `every 1h`, `config_schedule_script_postgres_backup` `off` ([schedule.md](schedule.md)).

### query
| Key | Default | Meaning |
|---|---|---|
| `config_sql_read_rows_default`, `config_sql_read_rows_max` | `100`, `10000` | Read page size, default and cap |
| `config_page_offset_max` | `10000` | Rows `page` may skip; deeper uses `after` ([crud.md](crud.md)) |
| `config_sql_read_relation_rows_max` | `100` | Rows per joined relation |
| `config_batch_items_max` | `1000` | Objects per batch create, update or user update |
| `config_query_runner_rows_max` | `5000` | Rows the admin SQL runners return |
| `config_export_rows_max` | `1000000` | Rows any CSV export sends, Atom's and a project's (every export goes through `func_<db>_export`); pages read it as `/info` `export_limit` |

### cache
| Key | Default | Meaning |
|---|---|---|
| `config_redis_cache_ttl_sec` | `3600` | TTL of `redis`-mode role and status lookups |
| `config_api_cache_inmemory_max_kb` | `102400` | Total stored (gzipped) bodies of the `inmemory` response cache per worker; over it the oldest go |
| `config_token_cache_max` | `10000` | Verified tokens cached per worker (LRU, reused until their `exp`); `0` off |
| `config_cache_rows_max_config` | `1000` | Rows of the `config` table loaded into `cache_config` (startup and `/admin/cache-sync`) |
| `config_cache_rows_max_users_role`, `config_cache_rows_max_users_deactivated`, `config_cache_rows_max_users_deleted` | `10000` each | Users loaded for the `inmemory` checks; a user not loaded is read from the database; `0` off |

### mssql
`config_mssql_pool_min_size` (`1`), `config_mssql_pool_max_size` (`10`), `config_mssql_pool_recycle_sec` (`1800`).

### queue, webhook
| Key | Default | Meaning |
|---|---|---|
| `config_queue_brokers` | `redis`, `rabbitmq`, `kafka`, `celery` | Brokers `?broker=` accepts on `/my/object-create` and `-update`; the Postgres queue is used from a project's own route |
| `config_queue_concurrency` | `10` | Jobs a consumer runs at once |
| `config_queue_retry_max` | `3` | Retries before a job is kept as failed (Postgres: `status` 2; brokers: `<task>_failed`) |
| `config_queue_retry_wait_sec` | `2` | First retry wait, doubled each time |
| `config_is_webhook_active` | `False` | Runs the webhook delivery loop in the app ([webhook.md](webhook.md)) |
| `config_webhook_verify_scheme` | `standard`, `stripe`, `github`, `shopify`, `razorpay` | How each provider signs incoming webhooks; a project adds its own, checked at startup |

Broker connections: `config_rabbitmq_url`, `config_kafka_url`, `config_kafka_username`, `config_kafka_password`, `config_celery_url` ([queue.md](queue.md)).

### blob, email, mobile, ai
| Key | Default | Meaning |
|---|---|---|
| `config_blob_services`, `config_email_services`, `config_mobile_services`, `config_ai_services` | `s3, azure`; `ses, resend, azure`; `sns, fast2sms, azure`; `gemini, openai, anthropic` | The values a route's `service`/`ai` param accepts; startup refuses an unknown AI name |
| `config_blob_size_max_kb` | `500` | Largest uploaded file |
| `config_blob_upload_max` | `100` | Files per upload request |
| `config_blob_upload_expire_sec`, `config_blob_preview_expire_sec` | `3600` | Presigned upload and preview URL lifetimes |
| `config_blob_container_sas_expire_sec` | `900` | Lifetime of `/admin/blob-container-sas-create`'s read token |
| `config_blob_container_allowed` | `[]` | Buckets or containers the user blob routes may use (others 403); admin routes reach any ([storage.md](storage.md)) |
| `config_ai_model_gemini`, `config_ai_model_openai`, `config_ai_model_anthropic` | `gemini-2.5-flash`, `gpt-4.1-mini`, `claude-opus-5-5` | Model the query AI routes ask |

Credentials: `config_resend_url`, `config_resend_key`, `config_fast2sms_url`, `config_fast2sms_key`, `config_openai_key`, `config_gemini_key`, `config_anthropic_key` (opens `client_anthropic`).

### aws, azure, sftp, monitoring
- `config_aws_access_key_id`, `config_aws_secret_access_key`, `config_aws_s3_region_name`, `config_aws_sns_region_name`, `config_aws_ses_region_name`.
- `config_azure_account_name`, `config_azure_account_key` (Blob), `config_azure_email_connection_string`, `config_azure_sms_connection_string`, `config_azure_sms_from_number` (the only Azure SMS sender).
- `config_sftp_host`, `config_sftp_port`, `config_sftp_username`, `config_sftp_password`, `config_sftp_known_hosts_path` (default `~/.ssh/known_hosts`; add with `ssh-keyscan -p <port> <host> >> <file>`), `config_is_sftp_host_verify` (`True`; `false` only for a trusted server on a trusted network).
- `config_sentry_dsn`; `config_sentry_traces_sample_rate` (`0.05`: share of requests traced; every error is still sent).

### table
- `config_public_create_honeypot` (`"website"`): a hidden form field only bots fill; `/public/object-create` refuses a row where it has a value and drops it when empty. `None` turns it off.
- `config_mongodb_my_create_allowed` (`{"test": ["post"]}`): collections `/my/mongodb-object-create` may write, `{database: [collection]}`.

## config_api
One entry per route and method, keyed `"METHOD /path"`: `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, or `WS` for a websocket (`"GET /info"`, `"WS /my/message-socket"`); a path that answers several methods has one entry each, and HEAD gets the GET entry. A path with `{name}` covers every path it matches; an exact path is looked up first. A request to no route gets no entry, no checks and no log row. Startup refuses a plain `"/path"` key (naming its new key; `venv/bin/python -m script.config_api_method` rewrites a project's), a route method without an entry, an entry without a route, a repeated `id`, a project id under 200, an unknown key, an `/admin/*` route with neither `user_check_permission` nor `user_check_role`, and a role, permission or user check with an empty `auth` ([backend.md](backend.md)).

| Key | Value | Meaning |
|---|---|---|
| `id` | int | Unique; a project's from 200; the permission id and `log_api.api_id` |
| `auth` | list | Credentials accepted (401 otherwise): `[]` public (an access token or API key sent there only identifies the caller; any other token is ignored), `["jwt"]`, `["api_key"]`, or both ([auth-api-key.md](auth-api-key.md)) |
| `is_active` | bool | `False`: 404 |
| `user_check_role` | `{"mode", "roles": [..]}` | Only these roles (403) |
| `user_check_permission` | `{"mode"}` | Only users whose `users.permissions` holds this `id` (403) ([auth-permission.md](auth-permission.md)) |
| `user_check_deactivated`, `user_check_deleted` | `{"mode"}` | Refuse a deactivated or deleted user (403); every route with a credential gets them from the global settings unless it sets its own (`None` included) |
| `rate_limit` | `{"mode": "redis"\|"inmemory", "limit", "window_sec"}` | 429 past `limit` per window, per entry and user or IP |
| `cache` | `{"mode": "redis"\|"inmemory", "ttl_sec", "is_per_user"}` | Cache 200 responses |
| `is_connection_param` | bool | `?connection=<name>` picks the database (unknown 404); without it `?connection=` is 400. The route reads `request.state.connection` ([database.md](database.md)) |
| `is_background` | bool | Lets a caller send `?is_background=true` (202 at once, run in a task); else the flag is 400 |
| `is_disable_cache` | bool | Lets a caller send `?is_disable_cache=true` to skip `cache`; else the flag is 400 |
| `is_log_api` | bool | `False` keeps the route out of `log_api` (Atom: pages, health checks, `/pgweb`) |
| `webhook_verify` | `{"scheme", "secret": "<config_ setting>"}` | Runs only with a valid signature of the raw body; `auth` must be `[]` ([webhook.md](webhook.md)) |
| `ip_allow` | list of IPs or CIDRs | Other callers 403, before the body is read |
| `token_verify` | `{"secret", "in": "header"\|"query", "name"}` | The header (default `x-webhook-token`) or query value must equal the secret, else 403 |

WebSocket entries take only `id` and `is_active`.

### Modes
The role, deactivated and deleted checks share one `users` query per request (`func_middleware_user_row_reader`).

| Mode | Reads | Use |
|---|---|---|
| `token` | the token's claim | Fastest, no query; stale until the next login or renewal |
| `redis` | Redis `user_state`, cached `config_redis_cache_ttl_sec` | Busy routes with several workers |
| `realtime` | the `users` row | Admin and destructive routes: blocks at once |
| `inmemory` | the worker's startup snapshot (reloaded by `/admin/cache-sync`; a user missing from it is read) | One worker only |

## Schemas
`config_postgres_schema_<name>` is applied at startup to the database of `config_postgres_url_<name>`, master first. `config_postgres_schema_master` (Atom's tables) is required; another database gets exactly what its own schema lists, and a database without one is closed to every table route. Startup stops on a schema naming a database without a URL, and when API logging is on and `log_api` is in no schema or in two ([database.md](database.md)).

### Parts
A schema is `{"table", "control", "sql"}`, in that order; every part is optional. **Database rules** hold even against raw SQL; **API rules** only through Atom's table routes (a project route or a SQL runner is not bound).

| Part | Meaning |
|---|---|
| `table` | `{table: {"column": [...]}}`, nothing else per table ([column keys](#column-keys)) |
| `control` | The database's rules in four parts: `global`, `table`, `row`, `tier` ([control](#control)) |
| `sql` | `{name: sql or [sql]}`: the project's own SQL (functions, triggers, hypertables), run at every start after the tables |

```python
config_postgres_schema_reports = {
"table": {
"task": {"column": [
{"name": "id", "datatype": "bigint", "identity": "always", "is_primary_key": True},
{"name": "created_at", "datatype": "timestamptz", "default": "now()", "index": ["btree(created_at)"]},
{"name": "created_by_id", "datatype": "bigint", "index": ["btree(created_by_id,id)"]},
{"name": "assigned_to_id", "datatype": "bigint", "index": ["btree(assigned_to_id,id)"], "ownership": ["read", "update"]},
{"name": "status", "datatype": "smallint", "allowed_values": [1, 2], "int_mapping": {1: "Open", 2: "Done"}},
{"name": "note", "datatype": "text", "read_blocked": ["private"]},
]},
},
"control": {"table": {"retention_day": {"task": 365}}, "tier": {"private": {"read": ["task"]}, "my": {"create": ["task"], "read": ["task"], "update": ["task"], "delete": ["task"]}, "admin": {"read": ["*"]}}},
"sql": {},
}
```

Another database's schema is written whole, as above. Master's is written in `config_extend.py` from Atom's ([extend.md](extend.md#extend-atoms-dictionaries)). A control-only schema (`{"control": {"tier": {"admin": {"read": ["*"]}}}}`) gates a database whose tables were made outside Atom; `{}` opens nothing. A key ending in `_disabled` is enforced by the database, one ending in `_blocked` by Atom's routes.

### Column keys
| Key | Enforced by | Meaning |
|---|---|---|
| `name` | structure | `id` is optional; when present it is an integer (update, delete, relation fetch and the default order use it; a table without it answers 400 there) |
| `datatype` | structure | Postgres type (`bigint`, `text`, `jsonb`, `geography(Point, 4326)`, `vector(768)`); compared exactly with modifiers and arrays (`varchar(100)` to `varchar(200)` is a change, `int[]` = `integer[]`) |
| `identity` | structure | `"always"` or `"by_default"`, on an integer primary key |
| `is_primary_key` | structure | On each primary key column (one, several, or none); such a column takes only `name`, `datatype`, `identity`, `is_primary_key` |
| `default` | structure | Value or expression (`"now()"`, `1`), compared exactly, casts aside |
| `generated` | structure | `GENERATED ALWAYS AS (...) STORED`; takes no `default`, `is_not_null`, `allowed_values`, `regex`, `check`, `unique` or `old_name`; rebuilt when it changes ([crud-search.md](crud-search.md)) |
| `old_name` | structure | Previous name: renamed at start, data kept |
| `index` | structure | One text per index: `btree`, `gin`, `gin_trgm`, `gist`, `hnsw`; a btree column may add its order (`btree(score desc nulls last,id)`) or be `lower(col)`/`upper(col)` (`btree(lower(email),role)`) |
| `is_not_null` | database | `NOT NULL` |
| `unique` | database | One column list per constraint: `[["code", "type"]]` |
| `check` | database | A `CHECK` clause |
| `allowed_values` | database | The only values (ints or texts), a `CHECK` |
| `regex`, `regex_message` | both | Format checked by the API on every write (error `regex_message`, default `<column>: invalid format`) and a `CHECK` (existing rows must match); `users.password` by the API only, before hashing. No single quote; not on arrays |
| `int_mapping` | display | Labels of an int column's codes (`{1: "Open"}`, `None` for no value); same codes as `allowed_values` when both are set; served by `/info` |
| `read_blocked` | API | Tiers (`my`, `public`, `private`, `admin`) that may not select, filter, sort or group by it. Atom's `users.password`, `totp_secret`, `totp_recovery`, `api_key.key_hash`, `webhook.secret` list all four |
| `write_blocked` | API | Tiers whose create and update refuse it (400). `["my"]`: admins only (`users.role`, `permissions`, `deactivated_at`, ...); all four: only Atom or the database (`users.is_protected`, `last_active_at`, `password_changed_at`, `totp_*`) |
| `ownership` | API | `/my` actions (`read`, `update`, `delete`) that may find a user's rows by this column (`?ownership_column=`); `created_by_id` is always the owner and takes no key. The users-delete worker cleans a deleted user's rows by the `delete` owners ([ownership.md](ownership.md)) |

Any other key stops startup. The API keys bind only Atom's table routes (through `func_object_access`) and, for `users`, the user routes.

Audit columns need no key: `created_at` (`now()`), `created_by_id` (the token's user; the owner), `updated_at` (trigger, `control.global.is_updated_at_set`), `updated_by_id`, `deleted_at`, `deleted_by_id` (soft delete) are filled by Atom or the database; a request sending one gets 400 (`AUDIT_COLUMNS` in `function/object.py`).

### Users columns
Users live in `master` only. Three flat settings in `# auth` plus the column keys say what the user routes do with a column:

| Setting / key | Meaning | Atom's columns |
|---|---|---|
| `config_users_token_column` | In the token and the API-key user (`request.state.user`); `id` always added | `deactivated_at`, `deleted_at`, `role`, `permissions`, `username`, `id_ext` |
| `config_users_private_read_column` | The only columns `/private/user-read` returns, filters and sorts; `id` always added | `created_at`, `deactivated_at`, `role`, `permissions`, `username`, `name` |
| `config_users_update_alone_column` | Changed alone in its own request (`{password}`, `{email, otp}`) | `username`, `email`, `mobile`, `password` |
| `"write_blocked": ["my"]` | Refused by `/my/user-update` and `/admin/user-create`; set with `/admin/user-update` | `role`, `permissions`, `totp_enabled_at`, `verified_*`, `deactivated_*`, `parent_id`, `source`, `id_ext`, `oidc_<provider>` |

```python
# config_extend.py, # atom
config_postgres_schema_master = {**base_config_postgres_schema_master, "table": {**base_config_postgres_schema_master["table"], "users": {"column": [
*base_config_postgres_schema_master["table"]["users"]["column"],
{"name": "company_id", "datatype": "bigint", "write_blocked": ["my"]},
]}}}
config_users_token_column = [*base_config_users_token_column, "company_id"]
```

A route reads it as `request.state.user["company_id"]` (a change reaches the token at the next login). Startup refuses a name that is not a `users` column, a repeat, `password` or a `private` `read_blocked` column in the private read list, and a check that needs a token column without it (`user_check_permission` mode `token` needs `permissions`; the global checks in `token` mode need `deleted_at` / `deactivated_at`).

### control
One per database, four parts in this order; every part and key is optional (a key left out is empty, a switch its default).

```python
"control": {
"global": {"extension": [...], "is_updated_at_set": True, "is_protected_delete_disabled": True, "is_truncate_disabled": True},
"table": {"buffer_limit": {table: rows}, "retention_day": {table: days}},
"row": {"update_disabled": [tables], "delete_disabled": [tables], "delete_max": {table: rows}},
"tier": {"public": {"create", "read"}, "private": {"read"}, "my": {"create", "read", "update", "delete", "delete_all"}, "admin": {"create", "read", "update", "delete"}},    # each action: [tables]
}
```

| Key | Enforced by | Meaning (Atom's master) |
|---|---|---|
| `global.extension` | structure | Extensions installed at start (`postgis`, `pg_trgm`, `btree_gin`, `vector`); one that can't be installed is skipped with a warning, and a column needing it stops startup |
| `global.is_updated_at_set` | database | Trigger sets `updated_at` on update (`True`) |
| `global.is_protected_delete_disabled` | database | Trigger refuses deleting a row with `is_protected = true` (`True`) |
| `global.is_truncate_disabled` | database | Trigger refuses `TRUNCATE` on every table (`True`); a database that truncates on purpose sets `False` |
| `table.buffer_limit` | API | Rows held for a buffered create, 10-5000 (default 100; `log_api` 1000) |
| `table.retention_day` | script | Days kept, 1-36500 ([cleanup](#automatic-cleanup-retention_day); `otp` 1, `log_api` 7, `script_run` 90, `queue_job` 30) |
| `row.update_disabled` | database | Trigger refuses every `UPDATE` (`log_api`, `api_key`, `log_users_password`) |
| `row.delete_disabled` | database | Trigger refuses every `DELETE` (`users`, `config`, `log_users_password`, `log_users_delete`) |
| `row.delete_max` | database | One `DELETE` may remove at most this many rows (`users` 100); never on a table the cleanup or the users-delete worker purges, nor a hypertable |
| `tier.public.create`, `.read` | API | `/public/*` object and table routes; a create needs a `created_by_id` column (left empty) |
| `tier.private.read` | API | `/private/*` object and table routes, all rows |
| `tier.my.create`, `.read`, `.update`, `.delete`, `.delete_all` | API | `/my/object-*`, own rows only; the table needs `created_by_id` (and `updated_by_id` for update) |
| `tier.admin.create`, `.read`, `.update`, `.delete` | API | `/admin/object-*`, `table-column-*`, `/admin/postgres-import`; `["*"]` |

A table not listed is closed to that tier and action, admin included: 403 naming the fix (`add "task" to control.tier.my.delete in config_postgres_schema_master`). An `/admin` table route needs both its id in `users.permissions` and the table in `tier.admin.<action>`. `["*"]`, alone, only in the `tier.admin` lists. Each route checks the `control` of the database it runs on (`?connection=`), with no fallback to master. A `relation=` read needs the tier's read on every joined table. `users` is in no write list: its rows change only through the user routes (`/admin/postgres-import` still imports it under `["*"]`, hashing passwords).

Bound by `control` and the column keys: the `/public`, `/private`, `/my`, `/admin` `object-*` and `table-column-*` routes, `relation=` joins and `/admin/postgres-import`. Not bound: the query runners and query AI, PgWeb, the `/admin/postgres-*-read` info routes, user and `/auth` routes, message routes, ClickHouse, SQL Server and MongoDB routes, and project routes (unless they call `func_object_access`).

Startup refuses: an unknown part or key; `*` outside `tier.admin` or with other names; a `table` or `row` key naming a table not in `table`; `users` in a write list; `row.update_disabled` on `users`, `otp`, `script_run` or `queue_job`; an update list on a table in `row.update_disabled` or a delete list on one in `row.delete_disabled`; a `tier.my` list on a table without `created_by_id` (or, for read, update and delete, a column with that `ownership`); `table.retention_day` on `users`, `config`, a table in `row.delete_disabled` or `row.delete_max`, a protected table, or one without `created_at`; and, once the tables are read, a tier list naming a table missing from that database. A project keeps Atom's tables in the `my`, `public` and `private` lists; the `admin` lists are its to narrow.

## config_options
Option lists set in code, served by `/info` `options`. Atom's: `country` (249, ISO 3166), `country_dial_code` (`{code, name, dial_code}`), `currency` (154 ISO 4217, `{code, name, symbol}`), `language` (183 ISO 639-1, `{code, name}`), `timezone` (IANA names and `UTC`), from `files/`. A value is a list or a file path from the project root (`.txt` one item per line, `.json` a list), loaded once at start; a missing file, another extension or bad JSON stops startup.

```python
config_options = {**base_config_options, "city": "files_extend/city.txt"}
```

## Labels (int_mapping)
Labels of integer codes live on the column (`int_mapping`). Atom labels the codes it writes: `users.role` (`config_users_role_label`), `users.permissions` (each `user_check_permission` route's id → its key, `"DELETE /admin/object-delete"`, never written by hand), `blob.type`, `script_run.status`, `queue_job.status`, `log_api.method`, `log_api.response_type`, `log_users_delete.type`, `log_users_delete.worker_status`. A project labels its roles in `config_users_role_label` and its columns with `int_mapping`. Labels are display only: they grant nothing and limit nothing (`allowed_values` does).

## /info
| Key under `message` | Meaning |
|---|---|
| `atom_version` | `ATOM_VERSION` |
| `api_list` | Every route path |
| `int_mapping` | Every label: database → table → column → `{code: label}` (codes are strings in JSON: `info.int_mapping.master.users.role["2"]`) |
| `options` | `config_options` |
| `export_limit` | `config_export_rows_max` |
| `is_totp_enabled` | Two-factor is configured |
| `oidc_provider` | Each provider's `issuer` and `client_id` |

## Automatic cleanup (retention_day)
`script/postgres_cleanup.py` runs on `config_schedule_script_postgres_cleanup` (every hour) and, in every database, deletes rows older than each table's `control.table.retention_day`, 5,000 at a time with short pauses; each run is a `script_run` row with one step per `<db>.<table>`. A `script_run` still running and a `queue_job` still waiting are kept whatever their age. `otp`'s retention must exceed `config_otp_expire_sec`. Space is reused after vacuum; files do not shrink.

`log_api` holds about requests per day × days at 150-200 bytes a row plus indexes (1M requests a day at 7 days: about 7M rows, 2.5 GB). Raise its days for audits, or move it to its own database with `config_postgres_db_log_api`:

```python
"control": {**base_config_postgres_schema_master["control"], "table": {**base_config_postgres_schema_master["control"]["table"], "retention_day": {**base_config_postgres_schema_master["control"]["table"]["retention_day"], "log_api": 30}}}
```
