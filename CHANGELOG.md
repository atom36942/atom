# Changelog

Every Atom release with notes, newest first. Versions follow [semver](https://semver.org): **major** when projects must change their code or commands (its entry says what to change), **minor** for new features, **patch** for fixes. The version lives in `ATOM_VERSION` in `sync.py`; each one is a git tag `vX.Y.Z` and a GitHub Release, created by CI once its tests pass. Versions not listed here (before 7.0.0, and minor or patch releases between notes) have no notes beyond their commits.

Pin or roll back a project to a version: `python3 sync.py --ref v15.6.1` ([docs/sync.md](docs/sync.md)).

## [37.0.0] - 2026-12-18

**Upgrade (projects must change):** only a project that set `config_is_pgweb_enabled`, linked to `/page/pgweb` or `POST /pgweb` (both now 404), or called a `func_pgweb_*` function.
- **PgWeb is removed**: the page `/page/pgweb`, `POST /pgweb` (id 9), `config_is_pgweb_enabled`, `client_postgres_pgweb` and every `func_pgweb_*` function. It moved to [pgquark](https://github.com/atom36942/pgquark), a standalone Postgres client that runs on the developer's machine; use it instead.
- Drop `config_is_pgweb_enabled` from `config_extend.py` and `.env`: startup names it if it is still set.
- `func_pgweb_ident` → `func_postgres_ident` (same arguments); the users-delete worker uses it.
- Route id 9 stays free; it was never a permission id, so `users.permissions` needs no change.

## [36.1.0] - 2026-12-16

**Features:**
- `/<tier>/object-read-export` takes `label=true`: columns with an `int_mapping` are written as their words (`status` 2 → `Approved`), the same words `/info` gives pages; a code without a word stays the number.
- `/<tier>/object-read-export` takes `relation`, each one column after the row's in the same streamed query: `created_by_id,users,id,fetch,username` adds `created_by_id_username`; `count`, `sum`, `avg`, `min`, `max` add `<table>_<op>`. A list of rows in one cell is refused. `func_postgres_read_export` takes `relation` and `labels`, `func_postgres_export` and `func_export_csv_stream` take `labels`.

## [36.0.7] - 2026-12-15

**Fixes:**
- CI and `docker-compose.yml` test on PostgreSQL 18 with PostGIS 3.6 (`postgis/postgis:18-3.6`, was 17-3.5), the version Atom is deployed on.

## [36.0.6] - 2026-12-13

**Fixes:**
- Packages: anthropic 2.17.0, clickhouse-connect 1.14.0, cryptography 51.0.1, fastapi 0.165.1, google-genai 3.7.0, openai 3.65.0, coverage 7.18.0, sentry-sdk 3.0.2, uvicorn 0.55.0.
- CI: pip-audit skips orjson 3.13.0's four advisories (PYSEC-2026-4403 to 4406) until orjson has a fixed release.

## [36.0.5] - 2026-12-07

**Fixes:**
- Pages: corners follow one rule on every page (`static/`): `--radius` (6px) on every control (buttons, inputs, selects, textareas, search boxes, tabs, menu items, the login fields and button), `--radius-lg` (12px) on containers (cards, panels, dialogs, menus, table wraps, toasts), `--radius-sm` (4px) on small inner parts (buttons inside a field, the × in a field, chips, small badges); pills stay 999px and avatars and dots 50%.

## [36.0.4] - 2026-12-05

**Fixes:**
- Packages: anthropic 2.14.0, asyncssh 2.24.2, httpx 0.29.0, openai 3.60.0, redis 8.2.0, coverage 7.17.5, sentry-sdk 3.0.1.
- Sentry: start-up works on sentry-sdk 3 (`profiles_sample_rate` and `send_default_pii` were removed); traced requests are still profiled, and user info and cookies are still not sent.

## [36.0.3] - 2026-12-05

**Fixes:**
- Pages: My profile's tabs are Login, Account, Profile, and it opens on Login; 12px between the tabs and the first card.

## [36.0.2] - 2026-12-01

**Docs:**
- AGENTS.md: a database made outside Atom takes a `control`-only schema (just `tier`); a Default for the write `mode` (`now`, `buffer` only for rows a crash may lose, a broker only when the write may wait).

## [36.0.1] - 2026-12-01

**Docs:**
- CHANGELOG: wording of the 36.0.0 upgrade note.

## [36.0.0] - 2026-12-01

**Upgrade (projects must change):** only calls that send the removed params; none of Atom's pages do. Each removed param gets 400 naming its replacement, never a different action.
- **`mode` is the write mode** on every object create and update ([docs/write-mode.md](docs/write-mode.md)). `?broker=redis` on `/my/object-create` and `/my/object-update` → `?mode=redis`. Create routes (`/public`, `/my`, `/admin`) take `now` (default), `buffer`, `redis`, `rabbitmq`, `kafka`, `celery`; update routes (`/my`, `/admin`) the same but `buffer`. Broker values come from `config_queue_brokers`.
- **A delete deletes** ([docs/delete.md](docs/delete.md)). `/my/object-delete`, `/admin/object-delete`, `/my/user-delete` and `/admin/user-delete` lose `mode`. A soft delete is an update sending `deleted_at` (any value; Atom stores the database's `now()` and `deleted_by_id`, and a row already deleted keeps its first deletion); `deleted_at: null` restores. Setting it needs the table in `control.tier.<tier>.delete` too. `mode=soft` → `PUT /<tier>/object-update` `{"id": 5, "deleted_at": "now"}`; `mode=restore` → `{"id": 5, "deleted_at": null}`; users: `/admin/user-update` and `/my/user-update` the same (root's and an admin's own `deleted_at` never change).
- **Import `mode` is a query param**: `POST /admin/postgres-import?mode=create`, with `table` and `file` still in the form. A CSV update with a `deleted_at` column soft deletes or restores.
- **`POST /admin/blob-container-update` → `POST /admin/blob-container-write`** (permission id 80 kept), query `service`, `mode`, `container`; `func_blob_container_update` → `func_blob_container_write`.
- **MongoDB is removed**: `POST /my/mongodb-object-create` (id 34), `POST /admin/mongodb-import` (id 76), `client_mongodb`, `func_mongodb_create`, `func_mongodb_import`, `config_mongodb_url`, `config_mongodb_my_create_allowed` and the `pymongo` dependency. It was create and import only, and Postgres `jsonb` keeps documents with indexes, transactions and Atom's access rules. Startup names a removed setting still set; a project that needs MongoDB opens its own client with `func_extend_client`. Users granted 76 keep a stale id: `UPDATE users SET permissions = array_remove(permissions, 76::smallint) WHERE 76 = ANY(permissions)`.
- Removed: `func_object_soft_delete`, `func_user_soft_delete`.

**Features:**
- Broker modes on `/public` and `/admin` object create and `/admin/object-update`; every check of the route runs before a job is queued.
- `/my/message-inbox-read` `mode` is optional, default `all`.
- New docs: [write-mode.md](docs/write-mode.md) (now, buffer or a broker: when rows are written and what a crash loses) and [delete.md](docs/delete.md) (delete, soft delete, restore, deactivate).

## [35.0.3] - 2026-12-01

**Fixes:**
- Pages (api, message, monitor): a password field's eye shows only while the field has text, like its ×.
- Pages: My profile has three centred tabs just below the dialog's header: Account (Identity, Access), Login (Login details) and Profile; Update password returns to Login.

## [35.0.2] - 2026-12-01

**Fixes:**
- Pages (api, message, monitor): a field's × is always its last icon, at the right end, so it lines up in every field; a password field's eye sits just left of it, and the text stops before both.

## [35.0.1] - 2026-11-30

**Docs:**
- [auth.md](docs/auth.md#your-own-token-check): checking a credential Atom doesn't know (a partner's token, custom logic) in a public route; send it in its own header or `Authorization: Token`, never `Bearer` (Atom reads that on every route); `token_verify` for a fixed shared secret.

## [35.0.0] - 2026-11-30

**Upgrade (projects must change):**
- **config_api keys are `"METHOD /path"`** (`"GET /info"`, `"DELETE /admin/object-delete"`; `"WS /path"` for a websocket, `"WS /my/message-socket"`). Startup refuses a plain `"/path"` and names its new key. After `python3 sync.py`, run `venv/bin/python -m script.config_api_method` (rewrites `config_extend.py`'s keys from the routes' methods, keeps formatting, prints each change), then `venv/bin/python -m script.check`.
- **API key scopes** are `"METHOD /path"` keys: `/my/api-key-create` refuses a plain path, and a key created with plain-path scopes gets 403; create it again with the new scopes (or update `api_key.scopes` in the database).
- Permission labels (`/info` `int_mapping.master.users.permissions`), `log_api.api_id` names, Monitor and `/my/api-usage-read` show the key with its method. Rate limits and the response cache count per entry (its id), so each method of a path has its own.
- `script.check`'s routes step also fails when a page's `fetch(path, { method: "X" })` names a method the route doesn't answer.

**Features:**
- One path may answer several methods, one entry each with its own id and checks (a provider's webhook: a GET handshake and POST events on one URL); "one path, one action" stays a default.
- Webhook scheme `meta` (WhatsApp Cloud API, Messenger, Instagram: `X-Hub-Signature-256` with the Meta app secret), with a WhatsApp example in `docs/webhook.md`.

## [34.0.1] - 2026-11-30

**Fixes:**
- Dependencies: `aiobotocore` 3.9.2 → 3.10.0, `pymongo` 4.19.0 → 4.20.1, `websockets` 16.1.1 → 17.4. No code change; `python3 sync.py` updates the venv.

## [34.0.0] - 2026-11-30

**Upgrade (projects must change):**
- **Settings renamed.** Startup refuses each old name in `.env` or `config_extend.py` and names the new one:

  | Old | New |
  |---|---|
  | `config_access_token_expires_sec`, `config_refresh_token_expires_sec` | `config_access_token_expire_sec`, `config_refresh_token_expire_sec` |
  | `config_otp_expiry_sec`, `config_otp_max_attempt` | `config_otp_expire_sec`, `config_otp_attempt_max` |
  | `config_blob_expire_sec_preview`, `config_blob_expire_sec_upload` | `config_blob_preview_expire_sec` (default now 3600, was 360000), `config_blob_upload_expire_sec` |
  | `config_blob_limit_size_kb`, `config_blob_limit_upload` | `config_blob_size_max_kb`, `config_blob_upload_max` |
  | `config_export_limit`, `config_batch_item_limit`, `config_query_runner_read_limit` | `config_export_rows_max`, `config_batch_items_max`, `config_query_runner_rows_max` |
  | `config_sql_read_limit_max`, `config_sql_read_limit_default`, `config_sql_read_relation_fetch_limit_max` | `config_sql_read_rows_max`, `config_sql_read_rows_default`, `config_sql_read_relation_rows_max` |
  | `config_cache_row_limit_config`, `_users_role`, `_users_deactivated`, `_users_deleted` | `config_cache_rows_max_config`, `_users_role`, `_users_deactivated`, `_users_deleted` |

  The `/info` key `export_limit` keeps its name.
- **Settings loading:** `config.py` no longer applies `.env` at import, so `import config` / `from config import x` gives code defaults only. Read settings with `config = func_config_read()` (every Atom script now does, `.env` keys included); `from config import` stays only for `config_extend.py`'s `# base`, and `script.check`'s rules step now fails on `import config` / `from config import` in any other `*_extend/` file. Malformed JSON (or the wrong kind) for a list or dict setting, or a non-integer for an int setting, now stops startup. A new `.env` key whose value is t/f/y/n/true/yes/on loads as a boolean. A setting with no typed default (`None`, or a key only in `.env`) whose name has the word `password`, `key`, `secret`, `token`, `dsn`, `url`, `username`, `user` or `number` always stays text (a digit-only password was an int).
- **AI:** the value `claude` is now `anthropic` (`ai=` in route bodies, `config_ai_services`, default `["gemini", "openai", "anthropic"]`); an unknown name in `config_ai_services` stops startup, and an unknown `ai` is 400 (no fallback to OpenAI). Models come from the new `config_ai_model_gemini`, `config_ai_model_openai`, `config_ai_model_anthropic`.
- **Routes renamed** (verb last; ids unchanged):

  | Old | New |
  |---|---|
  | `POST /private/send-email` | `POST /private/email-send` |
  | `DELETE /my/message-delete-thread`, `GET /my/message-inbox`, `GET /my/message-thread` | `DELETE /my/message-thread-delete`, `GET /my/message-inbox-read`, `GET /my/message-thread-read` |
  | `POST /my/object-create-mongodb` | `POST /my/mongodb-object-create` |
  | `GET /my/api-usage`, `POST /my/blob-preview-urls`, `POST /admin/blob-preview-urls` | `GET /my/api-usage-read`, `POST /my/blob-preview-url-read`, `POST /admin/blob-preview-url-read` |
  | `POST /admin/blob-container-ops`, `POST /admin/blob-container-sas` | `POST /admin/blob-container-update`, `POST /admin/blob-container-sas-create` (`service=azure` only) |
  | `GET /public/converter-number` | `GET /public/number-convert` |
  | `GET /admin/sync` | `POST /admin/cache-sync` |
  | `GET /admin/postgres-info`, `-schema`, `-slow-queries` | `GET /admin/postgres-info-read`, `-schema-read`, `-slow-queries-read` |

- **Methods and params:**
  - `/admin/object-delete` and `/my/object-delete` are `DELETE` with query params: `?table=<t>&ids=1,2` (a comma list or a JSON list), `mode` and `ownership_column` as before. `/my/blob-delete-all` is `DELETE`.
  - `?col` → `?column` and `?agg_col` → `?agg_column` on every `table-column-groupby` and `table-column-distinct` route.
  - The OTP send routes read the body only, unknown params refused: `/public/otp-send-email {service, email}` (sender from the new `config_otp_email_sender`, 500 when unset), `/public/otp-send-mobile {service, mobile}`, `/public/otp-send-mobile-sns-template {mobile}` (template from the new `config_sns_otp_template`; startup checks its keys). Azure SMS sends from `config_azure_sms_from_number` only.
  - `?is_background` and `?is_disable_cache` are 400 unless the route opts in (`"is_background": True` / `"is_disable_cache": True` in `config_api`). Atom opts in object create/update and postgres-import (background) and the `/private` and `/admin` groupby/distinct routes (cache).
  - `/admin/postgres-query-runner-write` ships `is_active: False`, and AGENTS.md says to leave it off (write through PgWeb on localhost or a script).
- **Behaviour changes:**
  - An unexpected exception type answers 500 "internal server error" (the real message goes to stderr and `log_api.error`); only a plain `Exception` or `ValueError`, or one with a `status_code`, stays 400 with its text. A value a column can't take (`column 'x': invalid value: ...`) and a CSV upload that is not UTF-8 stay 400. `TimeoutError` and `ConnectionError` are 503 "service unavailable".
  - `func_postgres_update` always returns the list of updated ids (`[]` when nothing matched), never `"updated"`.
  - `func_postgres_create`: rows of one call with different keys raise "object keys mismatch"; a one-row create serialises like a bulk one (a string sent to a jsonb column is stored as a JSON string); a NULL array stays NULL. `mode="flush"` is gone: `func_postgres_buffer_flush(...)`.
  - Filters: `a OR b` splits only when every part is a filter; commas and AND no longer split text or JSON `contains` values. `group_values` refuses null, and 1 and "1" are one group.
  - Schema sync compares type modifiers and defaults exactly, so a column whose length, precision or default differs gets `ALTER` at the next start. Index `btree(lower(col))` is accepted; users gets `idx_users_lower_email_role_btree` and `btree(last_active_at)`, `idx_users_password_btree` is dropped. Over-long CHECK/UNIQUE names are clamped and created at the next start.
  - `config_is_cors_allow_credentials` defaults to False. Pages get a Content-Security-Policy from the new `config_page_csp`, report-only while `config_is_page_csp_report_only` (default True). HSTS is sent when `config_is_prod`.
  - `config_blob_container_allowed` (new, default `[]`): user upload, presigned-upload and `/my` preview routes answer 403 until a container is listed.
  - New users column `password_changed_at` (trigger `users_password_changed_at`): a refresh token issued more than 5 s before a password change gets 401 (5 s for the database's clock running ahead).
  - PgWeb answers only a localhost Host (open `http://localhost:<port>/page/pgweb`); a read-only script with transaction control, `DO` or `CALL` is refused; integers beyond ±(2^53−1) come as JSON strings.
  - `/my/user-update` with `email` or `mobile` null is 400. Public export, groupby and distinct are rate limited. Startup refuses OIDC `link_email` on a `{tenantid}` issuer without `tenants`. The OTP email is plain text on every provider.
  - Every Atom script reads settings through `func_config_read()` (so `config_extend.py` applies); the users-delete worker purges past retention hourly instead of every poll, and reads the owned tables again for each batch of tasks it claims.
  - Webhooks: delivery runs in up to four loops per worker, at most a quarter of the master pool, each sending on its job's own connection; it uses its own HTTP client, which never goes through an `HTTP(S)_PROXY` from the environment (the app needs direct outbound HTTPS). `func_webhook_deliver_periodic_task` takes no `client_http`; `func_webhook_deliver(client_postgres=)` is the job's connection. `func_queue_postgres_job_take` calls `run(payload, conn)`: a project calling it directly adds the `conn` argument.
  - Kafka: group `atom_<task>` (was `atom`), starting at the oldest message: the first start may rerun kept messages.
  - `?is_background=true` requests count against `config_background_task_max` on their own: Atom's internal background work no longer fills the cap.
- **Now sync (drop the `await`):** `func_token_encode`, `func_token_decode`, `func_postgres_column_regex_check` (was `func_regex_check`), `func_number_convert` (was `func_converter_number`), `func_middleware_active_check`, `func_middleware_auth_check`, `func_middleware_api_response_error`.
- **Modules** (only `from function.<module> import` is affected; `app_state.func_*` and `from function import func_x` work with the new names):

  | Old | New |
  |---|---|
  | `clients.py`, `checks.py`, `storage.py`, `messaging.py`, `queues.py`, `query_runners.py` | `client.py`, `config_check.py`, `blob.py`, `message.py` (+ `email.py`, `otp.py`), `queue.py` (+ `producer.py`, `consumer.py`), `query_runner.py` (+ `postgres_query_runner.py`, `mssql.py`, `clickhouse.py`) |
  | `validation.py`, `data_import.py` (removed) | `postgres_schema.py`, `auth.py`, `object.py`; `mongodb.py`, `postgres_import.py`, `request.py` |
  | parts of `auth.py`, `export.py`, `background.py`, `schedule.py`, `app.py`, `middleware.py`, `pgweb.py` | `token.py`, `api_key.py`, `otp.py`, `user.py`; `postgres_export.py`; `postgres_connection.py`, `postgres_crud.py`; `script.py`; `admin.py`, `openapi.py`, `app_static.py`, `runtime.py`; `api.py` (`func_api_error`), `client.py` (`func_client_check`); `pgweb_common.py`, `pgweb_catalog.py`, `pgweb_rows.py`, `pgweb_query.py` |
  | `files/param_spec.py` | `function/route_param_spec.py` |

  Rule: `function/<f>.py` and `function/<f>_<part>.py` define only `func_<f>_*` (a test enforces it).
- **Functions renamed** (old → new; `script.check` names any call it no longer finds):
  - AI and app: `func_anthropic_json` → `func_ai_anthropic_json`; `func_ai_claude_json`, `_gemini_json`, `_openai_json` → `func_ai_anthropic_sql_json`, `func_ai_gemini_sql_json`, `func_ai_openai_sql_json`; `func_ai_client_check` → `func_ai_client(app_state, ai)`; `func_response_json` → `func_app_response_json`; `func_endpoint_json_wrap` → `func_app_endpoint_json_wrap`; `func_sentry_init` → `func_app_sentry_init`; `func_atom_version` → `func_app_atom_version_read`; `func_structure_init` → `func_app_structure_init`; `func_admin_sync` → `func_admin_cache_sync`.
  - Auth: `func_auth_user_login_fetch` → `func_auth_user_login_read`; `func_auth_check_user_active`, `_check_token_issued`, `_check_signup_role`, `_check_config` → `func_auth_user_active_check`, `func_auth_token_issued_check`, `func_auth_signup_role_check`, `func_auth_config_check`; `func_role_allowed_values` → `func_auth_role_allowed_values`; `func_token_check_secret_key` → `func_token_secret_key_check`; `func_mfa_token_encode` / `_decode` → `func_totp_mfa_token_encode` / `_decode`; `func_auth_login_finish` → `func_totp_login_finish`; `func_auth_login_totp` → `func_totp_login(app_state, client_postgres, mfa_token, code)`; `func_auth_oidc_user` → `func_oidc_user_find_or_create`; `func_root_user_permissions` / `_sync` → `func_user_root_permissions` / `_sync`.
  - Background: `func_postgres_buffer_flush_periodic_task` → `func_background_buffer_flush_periodic_task`; `func_inmemory_cache_cleanup_periodic_task` → `func_background_cache_cleanup_periodic_task`; `func_async_tasks_cancel`, `func_app_tasks_start`, `func_app_tasks_stop` → `func_background_tasks_cancel`, `_start`, `_stop`; `func_table_retention_cleanup` → `func_postgres_retention_delete`.
  - Startup checks: `func_check` → `func_config_check`; `func_check_int` → `func_config_int_check`; `func_check_log_api_table`, `_database_config`, `_postgres_schema`, `_settings_removed`, `_runtime_config`, `_api_route`, `_api_config`, `_postgres_connections`, `_config_extend_alias`, `_config_extend_keeps_atom` → `func_config_log_api_table_check`, `func_config_database_check`, `func_config_postgres_schema_check`, `func_config_removed_check`, `func_config_runtime_check`, `func_config_api_route_check`, `func_config_api_check`, `func_config_postgres_connections_check`, `func_config_extend_alias_check`, `func_config_extend_atom_check`.
  - Clients: `func_client_s3`, `_sns`, `_ses` → `func_client_aws(service=)`; `func_rabbitmq_close` → `func_client_rabbitmq_close`; `func_gemini_close` → `func_client_gemini_close`.
  - Schema and objects: `func_regex_check` → `func_postgres_column_regex_check`; `func_column_regex` → `func_postgres_column_regex_read`; `func_buffer_limit` → `func_postgres_buffer_limit_read`; `func_check_table_column_exists` → `func_postgres_table_column_check`; `func_config_api_names` → `func_postgres_api_name_dict`; `func_check_table_access`, `_table_not_users`, `_honeypot`, `_batch_limit` → `func_object_table_access_check`, `func_object_table_users_check`, `func_object_honeypot_check`, `func_object_batch_check`; `func_postgres_vector_columns` → `func_postgres_column_kinds(schema=)`.
  - Request, export, paging: `func_query_bool_parse` → `func_request_bool_parse(value, default=None)` ("ok" is no longer true; t/f/y/n are); `func_attach_user_audit_fields` → `func_request_audit_fields_add`; `func_extract_request_object_list` → `func_request_object_list_read`; `func_api_file_to_chunks` → `func_request_csv_chunks_read`; `func_csv_cell`, `_row`, `_stream`, `_response` → `func_export_csv_cell`, `_row`, `_stream(batches=, columns=)`, `_response`; `func_export_limit` → `func_export_limit_check`; `func_page_limit` → `func_postgres_page_limit_check`; `func_page_*` → `func_postgres_page_*`.
  - Middleware: `func_middleware_check_active`, `_auth`, `_user_status`, `_role`, `_permission`, `_ratelimiter`, `_ip_allow`, `_token_verify` → `func_middleware_active_check`, `_auth_check`, `_user_status_check`, `_role_check`, `_permission_check`, `_ratelimiter_check`, `_ip_allow_check`, `_token_verify_check`; `func_middleware_api_background(scope, request, config_background_task_max)`; `func_middleware_api_cache` takes `is_disable_cache`; `func_middleware_security_headers` takes `is_prod`.
  - PgWeb, queues, storage: `func_pgweb_insert_row`, `_update_cell`, `_delete_row` → `func_pgweb_row_insert`, `func_pgweb_cell_update`, `func_pgweb_row_delete`; `func_producer` → `func_producer_send` (and `func_producer_<broker>` → `func_producer_send_<broker>`); `func_run_broker` → `func_consumer_broker_run`; `func_consumer_run` → `func_consumer_task_run`; `func_consumer_postgres` → `func_consumer_postgres_open`; `func_blob_container_ops` → `func_blob_container_update`; `func_blob_preview_urls_get` → `func_blob_preview_url_read`; `func_email_resend_post` is removed.
  - Params: `func_postgres_table_column_groupby_read(column=, agg_column=, config_sql_read_rows_max=, config_page_offset_max=)` and `_distinct_read(column=, ...)` (were `col=`, `agg_col=`, `app_state=`); `client_password_hasher` is removed from the read functions; `func_postgres_query_ai` / `func_clickhouse_query_ai` take `ai`, `client_ai`, `model`; `func_ai_sql_generate(ai, client, model, prompt, name)`; `func_otp_send_mobile` takes no `sender`; `func_webhook_url_check` returns the checked address; `func_postgres_mark_read(app_state=, ...)`; `func_message_socket_auth` returns (user, exp); `func_postgres_schema_init` / `_steps` / `_users_init` take `root_user_password=` and `client_password_hasher=` (and no `app_state` for `_steps` / `_tables_init`). Inside `function/` steps call each other directly, so a test patches the module attribute, not `app_state.func_*`.
- **config_api:** the list form of `user_check_role` / `_deactivated` / `_deleted` is removed (startup says so).
- **Removed:** `script/postgres_ingestion.py`; `docs/faq.md` and `docs/audit.md` (their facts moved to the docs that own each topic); Motor (`client_mongodb` is now pymongo's `AsyncMongoClient`, pinned as `pymongo`; a project importing `motor` adds it under `# extend`).
- **Pages:** api.html's modals are `<dialog>` elements and its ids say what they hold (`catalogSearch`, `runBtn`, `responseBox`, `wsEndpoint`, `headersSection`, ...); its CSV is `api_catalog.csv`. pgweb.html's status bar is gone.
- **Kafka consumers** join the group `atom_<task>` (one group per task, so a restart rebalances only that task). A new group starts from the oldest kept message: before upgrading a Kafka consumer, let its old group drain, or messages still kept may run again.
- **PgWeb health** shows only the connected database; the new **Server** view (`action: "server"`) holds the rest: overview and settings, the login's permissions (superuser, managed-cloud admin role, monitor), every database's counters and connections, long queries in any database, and the login roles.

**Security:**
- Logins take the same time for unknown users and users without a password (dummy argon2 hash); the password is checked before the role, and each matching role is tried. Tokens carry `iat`.
- OTP sends are limited per recipient (`config_otp_send_per_hour_max`, 5 an hour; 429); Fast2SMS sends its key in a header, never the URL; TOTP disable clears the secret, last step and recovery codes; the static OTP checks the identifier first.
- The middleware strips the ASGI root path before looking up `config_api`, so a route served under `--root-path` keeps its auth.
- PgWeb strips comments and literals before its read-only and unbounded-write checks, so a `;` inside a string no longer splits a statement.
- Webhook deliveries connect to the address that passed the public-address check, pinned in the connection itself (the URL, Host, TLS name and connection reuse keep the host name, so two hosts on one address never share a connection), and a host with any private address is refused.
- On a public route (`"auth": []`) only an access token or an API key identifies the caller: a refresh or 2FA token no longer sets `request.state.user` (it stamped `created_by_id` on `/public/object-create` and keyed the rate limit).
- The password hash never leaves a read: `column=*` expands without blocked, tsvector and vector columns.
- S3 delete errors raise; a multi-file upload checks every file before uploading any; container SAS lasts 900 s (`config_blob_container_sas_expire_sec`).
- Redis and AI clients have timeouts (5 s; AI 600 s and 2 retries); exports set `idle_in_transaction_session_timeout`; `?is_background` requests are capped (`config_background_task_max`, 503 when full); the message socket checks deleted and deactivated users at connect.
- `script.check` scans Atom's own tracked files for keys, tokens and URL passwords (new patterns: Azure account keys, Google API keys, GitHub tokens, Atom `atk_` keys). CI runs with read-only permissions, actions pinned by commit SHA, and a newer push cancels an older pull-request run; every push to main runs to the end (its own concurrency group), and the release workflow has no group that could drop a pending release.

**Performance** (oha, 50 users, 1 worker, 33.0.1 → 34.0.0; full method in [docs/benchmark.md](docs/benchmark.md)):
- `/info` 11,534 → 13,727 req/s (+19%); cached `/public/object-read` 10,496 → 12,176 (+16%); `/private/object-read` 3,136 → 3,438 (+10%); `/my/object-read` 2,855 → 3,247 (+14%); `/my/object-create` 4,478 → 5,011 (+12%).
- CPU per request in-process: `/health` 40.2 → 32.0 µs, `/info` 51.5 → 37.1, cached read 59.3 → 42.4, private read 311 → 279, my read 338 → 296, my create 230 → 199.
- `in` lists and OFFSET are bound (`= ANY($n)`), so asyncpg reuses 3 statements instead of one per list length and page (mixed paging: 1,510 → about 1,200 µs). Exports read in batches of 5,000 (1M rows: 13.9 → 11.1 s, byte-identical). Startup 0.70 → 0.64 s, idle memory 164 → 154 MB; `import main` 0.49 → 0.41 s.
- `sync.py` reads every upstream file with one `git cat-file --batch` instead of one git process per file.
- Each worker freezes what startup built (`gc.freeze()`, about 100,000 objects): full garbage collections no longer scan it, so their pause drops from 23–29 ms to under 0.5 ms (CPU per request unchanged). Monitor's memory view counts the frozen objects and lists the object types made since startup.
- Passwords hash with the new `config_password_hash_profile`: `owasp` (default; argon2id 19 MiB, 2 passes, 1 lane) or `strong` (64 MiB, 3 passes, 4 lanes, the earlier default). A login or new password takes 19 MiB instead of 64 MiB and about a third less time (26 ms against 39 ms per verify here). Existing hashes keep their own cost and still verify; a password gets the profile when it is next set. Root's hash is rewritten once at the first start (root then logs in again); an unknown profile stops startup.
- `client_http` makes its transport (CA bundle, proxy settings) on its first request: about 2 MB less per worker that never calls out. The OpenAPI spec walks each route's source once instead of twice (startup about 6 ms less). Importing `main` and starting loads no optional SDK (a test keeps it so).

**Fixes:**
- Postgres queue workers survive database errors (backoff up to 30 s) and reopen a dropped LISTEN; Redis lock renewals and job finish failures are logged; a standby Redis consumer stops at the first SIGTERM; mark-as-read runs as a tracked background task.
- CHECK/UNIQUE constraint names over 63 bytes were never created; CSV import reads a UTF-8 BOM; SQL wraps survive a trailing comment; interval, point and range columns bind correctly; bulk inserts keep plain `json` objects and bytes.
- The root password is rewritten only when it changed, so restarts keep root's refresh tokens.
- api.html: the Raw view no longer changes values, the light theme hover is readable, cURL export quotes every value, a pasted cURL cannot inject markup, Escape closes only the top dialog, and the fake 0.8 s loading overlay is gone. Copy cURL shows a typed Authorization value as it is sent, a pasted or added Authorization row is never replaced by the page's token, and `--form-string` fields paste back. Message keeps unsent drafts per conversation, a sent message never stays as a draft, and a message the socket did not confirm goes back in the box with a note that it may have been sent; Monitor ignores answers from a tab left behind; with reduced motion, the atom page draws frames only while something changes. PgWeb's Download asks where to save only once the server answered, so a refused or unconfirmed query leaves no empty file.
- A test that sat after a `__main__` guard (PgWeb filters) runs again; every test file lost its `__main__` guard.
- Tests: integration tests that boot the app share `AppTestCase`; Redis service tests moved to `tests/integration/`; source-text checks became behaviour checks (middleware order, the page route, user-create columns); new tests for the MSSQL retry, the message socket, the PgWeb route and the blob routes.
- `websockets` and `httpcore` (webhook delivery) are pinned; Docker copies files already owned by the app user, compiles bytecode at build and leaves tests and CI out of the image; `docker-compose.yml` binds services to 127.0.0.1.

**Docs:**
- Rewritten for an AI reader: one owner doc per fact, one plain template, no history; about 47% smaller (546 KB → 291 KB for `docs/` and `AGENTS.md`). `AGENTS.md` has a full task → doc index and five more rules (no `is_trusted=True` with request data, no session state on pooled connections, never around the body limits, never re-enable a route Atom ships inactive, queued jobs safe to repeat).
- Every doc was checked against the code; the new `tests/test_docs.py` keeps it so: links and anchors resolve, and every setting, function and route a doc names exists.

## [33.0.1] - 2026-11-29

**Docs:**
- **[tier.md](docs/tier.md)**: the route path in order (index, auth, my, public, private, admin), the four tiers and what each allows, opening a table to a tier, hiding columns per tier, and which tier to pick. `about.md`, `crud.md`, `config.md`, `auth-permission.md`, `AGENTS.md` and the readme link to it.

## [33.0.0] - 2026-11-29

**Upgrade (projects must change):**
- **`control` is grouped** into four parts, in this order: `global` (extension, `is_updated_at_set`, `is_protected_delete_disabled`, `is_truncate_disabled`), `table` (`buffer_limit`, `retention_day`), `row` (`update_disabled`, `delete_disabled`, `delete_max`, were `row_*`) and `tier` (`public`, `private`, `my`, `admin`, each `{action: [tables]}`, were `<tier>_<action>`). Move each key of `config_extend.py`'s `control` to its place; startup names the new path of an old key (`control.my_read moved in Atom 33.0.0 to control.tier.my.read`). Extending Atom's list:
  ```python
  "control": {**base_config_postgres_schema_master["control"], "tier": {**base_config_postgres_schema_master["control"]["tier"],
      "my": {**base_config_postgres_schema_master["control"]["tier"]["my"], "read": [*base_config_postgres_schema_master["control"]["tier"]["my"]["read"], "task"]}}},
  ```
  Tests reading `config_postgres_schema_master["control"]["private_read"]` read `["control"]["tier"]["private"]["read"]`.

**Docs:**
- **Tier** defined: `public`, `private`, `my` and `admin` are the tiers, the access levels of Atom's table routes ([about.md](docs/about.md#tiers), one line in `AGENTS.md`). "Tier" no longer means anything else in the docs: route groups, a user's role level and Rule or Default use their own words.

## [32.0.0] - 2026-11-29

**Upgrade (projects must change):**
- **Settings renamed** to the `config_is_*` pattern: `config_webhook_is_active` → `config_is_webhook_active`, `config_sftp_is_host_verify` → `config_is_sftp_host_verify`, `config_cors_allow_credentials` → `config_is_cors_allow_credentials` (startup names the new key if `.env` or `config_extend.py` still has an old one).
- **`POST /public/otp-verify`** (was GET): `type`, `value` and `otp` go in the body, never the URL.
- **Functions:** every public `func_*` takes keyword arguments only. Renamed or merged functions:
  - `func_auth_login_finish(app_state=, user=)` (was 5 arguments);
  - `func_middleware_check_user_status` (replaces the deactivated/deleted pair);
  - `func_query_runner_client_read` (replaces the MSSQL and ClickHouse client readers);
  - `func_page_limit` (replaces `func_message_limit`).
- **`connection`:** a route never lists `connection` in its params; it reads `request.state.connection`, which the middleware has already checked against `is_connection_param`.
- **Startup checks:** a path registered with two methods stops startup (one path, one method).
- **Status codes:** a wrong `/auth/login-password` answers 401, and `/my/user-update` with another user's id answers 403 (both were 400).

- **Log database is explicit again:** `config_postgres_db_log_api` (default `"master"`) names the database for the API log. Atom places its `log_api` table and that table's control entries there at startup, and writes, cleanup, Monitor and `/my/api-usage` follow it.
- **Messages:** each pair of users is its own conversation (5↔1 and 5↔9 no longer merge). The inbox and threads hide soft-deleted messages, pass the table gate, and mark as read in the database they read from.
- **Fixes:**
  - a cached reply keeps its content type;
  - a failed mark-as-read and a failed webhook delivery show on Monitor's App tab;
  - `/public` distinct validates `order`;
  - MSSQL and ClickHouse exports are named `<engine>_query_result.csv`;
  - `sync.py` says "same commit" correctly.
- **One implementation each:** duplicated logic in `function/` and `router/` is merged:
  - user state checks, the token cache, MSSQL retry, AI SQL, Resend, blob URLs, the client open/close, queue outcomes;
  - the object read/export/create/delete, group-by and distinct routes, through `func_route_*`.
  Handler names follow their paths (a test keeps it that way). Dead code is removed, and the scripts check their `.env` keys at start.
- **Pages:**
  - Monitor:
    - one Connections card ("server in use of `max_connections`", with this app's pool under it), master-only waiting locks;
    - Users created and Roles, RAM over time and Object types side by side at one height;
    - fixed column heads, and the log database named on Log API.
  - PgWeb:
    - opens on the first table;
    - the SQL runner always comes with the SQL tab;
    - 8 px between every card;
    - grouped header actions;
    - no stripes;
    - no size in the table header.
  - Every page and app: slim scrollbars, faint until hovered, and every search box says "Search".
  - atom.html: one modal per chapter, with short explained cards.
- **config.py** sections are reordered (app, database, auth and its relatives, cors, postgres, log_api, …), and `config_retention_day_user_soft_deleted` moved into auth. ruff adds PIE, PLW and RUF100.

## [31.0.0] - 2026-11-29

**Upgrade (projects must change):**
- **`log_api` is a small request log now**, so **drop it before deploying** (Atom recreates it at startup; only request logs are lost): `DROP TABLE log_api;` on the log database (master, unless a project moved it). A row holds codes instead of text: `api_id` (the route's `config_api` id; `/info` names it), `method` and `response_type` (smallint, named in `/info`'s int_mapping), `status_code`, `response_time_ms`, `ip_address` (`inet`), `error`, `request_id`. The query string, headers and bodies are kept only with `config_is_log_api_detail` (off by default). Only `config_api` routes are logged: **`config_is_log_api_all` is gone** (delete it from `.env` or `config_extend.py`). `/my/api-usage` answers `{api_id, api, count}`.
- **One path, one method:** startup stops when a path is registered with two methods; give each action its own path (`/user/user-read`, `/user/user-delete`). None of the known projects has one.
- **Queue names:** `func_producer`, `func_run_broker` and `func_consumer_run` take `broker=` and `task=` (were `queue=` and `channel=`); `?queue=` on `/my/object-create` and `/my/object-update` is `?broker=`; `func_consumer_channels` is `func_consumer_tasks`; `config_queue_services` is `config_queue_brokers`.
- **`users.gender` is a smallint** (1 Male, 2 Female, in `/info`'s int_mapping; was text): startup converts the column, which works only while its values are empty or 1/2.
- **The Analytics page is gone:** its users, roles and permissions are Monitor's Users tab (`/page/analytics` answers 404). `GET /admin/monitor?view=` is `users` (default), `log_api`, `database`, `memory` or `app`; `requests`, `errors`, `background`, `redis` and `hours` are gone, `group=day|week|month` picks the users timeline.

- **Monitor:** five tabs. Users (totals, users created per day, week or month, roles, API permissions; every figure opens its users with the filter shown), Log API (traffic of the last 24 hours with methods, status codes, busiest, slowest and failing APIs, requests per day over the 7 days the log keeps), Database (the project's master only; Connections is the whole server's), Memory and App. Every bar shows its number; one table look everywhere.
- **PgWeb:** Database info and Database health are about the database in the URL; Health ends with the databases on the same server. Plain tables, no stripes, More > Refresh reloads either view.
- **Message:** the left panel is the Inbox (latest conversation per user); a users button starts a new conversation; `DELETE /my/message-delete-thread` deletes one conversation.
- **My profile:** Account and Profile tabs in the dialog header; new optional `users` columns (postal code, language, time zone, currency, picture, website and social links) with pick lists for country, currency, language and time zone (`config_options`, from `files/`).
- **Pages:** API page cleanup (plain table heads, short titles, short empty states), every search box's × is red, floating login labels, no cross-page links.

## [30.0.0] - 2026-11-28

**Upgrade (projects must change):** `queue_job.channel` is now `queue_job.task`. Every project's master database has `queue_job`, so **before deploying this version**, run once on it (in this order: rename, then deploy):
```sql
ALTER TABLE queue_job RENAME COLUMN channel TO task;
ALTER INDEX IF EXISTS idx_queue_job_channel_status_run_at_id_btree RENAME TO idx_queue_job_task_status_run_at_id_btree;
```
Without it, startup adds an empty `task` column next to the old `channel` (required, no default), and every job insert fails. Also: job names have no `channel_` prefix any more: the webhook job is `webhook_deliver`, and `?queue=` on the object routes sends `object_create` / `object_update` (a project's consumer started with the old names, or its SQL on `queue_job`, uses the new ones).

- **Job names are plain**, `<feature>_<verb>`: `webhook_deliver`, `object_create`, `order_sap_send`. The parameter of `func_producer` and `func_run_broker` stays `channel` (a Redis list, RabbitMQ queue or Kafka topic); on the Postgres queue it is stored in `queue_job.task`.
- **OTP by Resend and Fast2SMS reuse the app's HTTP client** (`client_http`) instead of opening a new connection per code.

## [29.1.0] - 2026-11-28

- **Failed queue jobs age out:** `queue_job` joins Atom's `control.retention_day` with 30 days, so `script/postgres_cleanup.py` deletes failed jobs (`status` 2: webhook deliveries or a project's jobs that ran out of retries) 30 days after they were queued; a job still waiting is never deleted, whatever its age. A project that keeps them longer sets its own number in `retention_day`.

## [29.0.0] - 2026-11-28

**Upgrade (projects must change):** `?queue=postgres` is gone from `/my/object-create` and `/my/object-update`, and so is `script.consumer_postgres`. A single create or update queued on Postgres wrote a job row, then the row, then deleted the job: write it in the request instead (drop `queue=postgres`). The other `?queue=` values (`redis`, `rabbitmq`, `kafka`, `celery`) are unchanged. A project that doesn't send `queue=postgres` changes nothing.

- The Postgres queue stays for work that is slow or must not be lost: a project's own route sends the job (`func_producer(queue="postgres", ...)`) and its own consumer in `script_extend/` runs it (`func_run_broker`); webhooks keep using it.

## [28.0.0] - 2026-11-28

**Upgrade (projects must change):** the AWS and Azure messaging clients are async, and `boto3` is gone.
- `app_state.client_ses`, `client_sns` and `client_s3` are aiobotocore clients, and `client_azure_email` / `client_azure_sms` are the Azure `.aio` clients: a project that calls one adds `await` (`await app_state.client_ses.send_email(...)`; Azure email: `await (await client.begin_send(message)).result()`), never `asyncio.to_thread`.
- `client_s3_resource` and `func_client_s3_resource` are removed; `func_blob_container_ops` no longer takes `client_s3_resource`, and emptying a bucket answers `deleted_count`. The package `boto3` is removed: a project that imports it adds it under `# extend`.
- A project that uses none of these changes nothing.

**What changed:**
- **OTP and email never wait for a thread:** SES, SNS, Azure email and Azure SMS are awaited on async clients, so a burst of logins no longer queues behind the few worker threads. Every service call in Atom is now async except Celery `send_task` (no async client), which still runs in a thread.
- `func_client_aws(service=...)` opens any async AWS client and `func_client_aws_close` closes it; `script.worker_users_delete` deletes S3 files through it.

## [27.0.0] - 2026-11-28

**Upgrade (projects must change):** `app_state.client_openai` is the async OpenAI client (`AsyncOpenAI`): a project that calls it adds `await` (`await app_state.client_openai.responses.create(...)`). A project that doesn't use it changes nothing.

- **No AI call blocks a thread:** the admin AI query routes call OpenAI through `AsyncOpenAI` and Gemini through its async side (`await client_gemini.aio.models...`), in place of running the sync SDKs in a worker thread; Claude was already async. Shutdown closes both.
- **Rule for other services:** the vendor's official SDK through its async client, imported only when its settings are set; plain HTTP on `client_http` only for a service without a maintained SDK ([AGENTS.md](AGENTS.md)). The vector example calls Gemini's async side.
- **Dependencies:** the python group bumped (anthropic 2.12.0, clickhouse-connect 1.13.0, FastAPI 0.165.0, google-genai 3.6.1, OpenAI 3.57.0, pydantic 2.14.4, python-multipart 0.0.34, Ruff 0.17.6, coverage 7.17.4).

## [26.0.0] - 2026-11-28

**Upgrade (projects must change):** Atom no longer has a Microsoft Graph or PostHog client.
- `client_msgraph`, `client_posthog`, `func_client_msgraph`, `func_client_posthog`, the `config_msgraph_*` and `config_posthog_*` settings and the packages `msgraph-sdk`, `azure-identity` and `posthog` are removed: Atom never called them, and they were about 275 MB of every project's venv. A project that uses either keeps it as its own client: its package under `# extend` in `requirements.txt`, its settings in `config_extend.py`, its client in `func_extend_client` ([docs/extend.md](docs/extend.md#project-clients-func_extend_client)); with the same name (`client_msgraph`, `client_posthog`), code that uses it does not change. A project that doesn't use them changes nothing.

**What changed:**
- **One client registry:** each Atom client is defined once in `func_client_registry` (`function/clients.py`) as `name: (open, close)`; `main.py` opens them all at once and closes them from the same list, in place of a line per client and a separate close function. When one fails to open, the ones that opened are closed and startup stops with its error (several name each).
- **Project clients:** optional `func_extend_client(*, app_state)` in `function_extend/` returns more entries in the same shape; they open with Atom's, close on shutdown and on a failed startup, and are `app_state.client_<name>`. `func_extend` and `app_state.extend` are unchanged.
- `client_rabbitmq` (the connection) is no longer on `app_state`; `client_rabbitmq_producer` closes it with the channel.

## [25.3.0] - 2026-11-28

- **`control` conflicts stop startup:** `my_update` / `admin_update` on a table in `row_update_disabled`; `my_delete`, `my_delete_all` / `admin_delete` on a table in `row_delete_disabled`; a `my_*` list on a table no user could own (no `created_by_id`, nor an `ownership` column for the action); `retention_day` on `config` (as on `users`) or on a table with `is_protected` while `is_protected_delete_disabled` is on. The cleanup itself also refuses `users` and `config`. Atom's own schema passes unchanged.

## [25.2.0] - 2026-11-28

- **My profile is the whole account.** Login details is gone from the account menu (now My profile, Sync, Settings, Logout). My profile shows the user in four cards, each with its own header: Account (ID, Created), Login details (Username, Password), Access (Role, Permissions) and Profile. The password and the Profile columns change from the pencil in their card's header (Update password, Edit profile, each its own dialog, returning to My profile); there is no Edit button at the bottom. The dialog is at most 640px high and scrolls inside.
- **A × in every editable text field of a dialog,** shown while it has text, in the theme's text colour (`inputClears`); password fields keep their eye.
- **Dark dialog headers:** on the dark theme a dialog header is a raised dark surface with the text colour (`--dlg-head-*` tokens), the blue kept for actions; the light theme keeps the blue header.
- The Permissions dialog is at most 520px high and scrolls inside; the account menu is narrower with even padding; Edit profile's fields share one width.

## [25.1.0] - 2026-11-28

- **One rule for `?connection=`:** every route that takes a `table` accepts it and checks that database's `control` lists (`/my/object-create`, `-update`, `-delete`, `-delete-all` and `/public/object-create` now too: a write reaches a database only when its schema lists the table in that group's write list); every other route is checked only by its login, role or permission id. `/admin/postgres-query-runner-write` takes `?connection=` like the other Postgres tools (id 86, one `INSERT`, `UPDATE` or `DELETE`). A project that had flagged these routes in `config_extend.py` may drop that entry.

## [25.0.0] - 2026-11-28

**Upgrade (projects must change):** admin is explicit too, and a database without a schema is closed.
- `control` has four admin lists, `admin_create`, `admin_read`, `admin_update`, `admin_delete`: the `/admin` object routes need the route's permission id **and** the table in that database's list. `["*"]` (every table of that database) is allowed only in these four. Atom's master lists are `["*"]`, so a project that extends `base_config_postgres_schema_master["control"]` changes nothing; a project may narrow them.
- Every other database's schema lists its admin tables, e.g. `"admin_read": ["*"]`, `"admin_create": ["gps_point"]`: without them `/admin/object-*` on `?connection=<name>` answers 403 naming the list.
- A database with only `config_postgres_url_<name>` and no `config_postgres_schema_<name>` (a read replica too) no longer follows master's rules: every table route refuses it (403). Give it a schema that lists what each group may read, e.g. `config_postgres_schema_replica1 = {"control": {"private_read": ["task"], "admin_read": ["*"]}}`. The query runners, pgweb and project code still reach it.
- `/my/profile` and `/private/user-read` no longer take `?connection=`: users live in master. Mark-as-read runs on the database the rows were read from.

**What changed:**
- **One access pattern for every group:** 12 lists (`public_create`, `public_read`, `private_read`, `my_create`, `my_read`, `my_update`, `my_delete`, `my_delete_all`, `admin_*`), each a list of tables of that database; closed unless listed. They apply to Atom's table routes only (routes that take a `table`: object and table-column routes under `/public`, `/private`, `/my`, `/admin`, relation joins, CSV import), never to the SQL runners, pgweb, user routes or the project's own routes.
- **Databases Atom doesn't manage:** a schema may be `control` only (`table` and `sql` optional), and access lists may name any table that exists in that database, made outside Atom; startup checks each named table exists there and stops naming a missing one. Atom never alters a table outside the `table` part, so `row_update_disabled`, `row_delete_disabled`, `row_delete_max`, `buffer_limit` and `retention_day` accept only tables of the `table` part. A table made outside Atom has no column rules: every column is visible to the groups it is opened to.
- An empty schema (`{}` or `{"table": {}, "control": {}, "sql": {}}`) is a database that opens nothing.

## [24.0.1] - 2026-11-28

- **Fix: a database whose schema has no tables yet followed master's rules.** Only a database with no `config_postgres_schema_<name>` at all (a read replica) follows master's; one with its own schema, even `{"table": {}, "control": {}, "sql": {}}`, is closed to every table route until its own `control` lists a table.

## [24.0.0] - 2026-11-27

**Upgrade (projects must change):** a schema is `{"table", "control", "sql"}` and a table only `{"column": [...]}`; startup stops on each removed setting or key and names its replacement.
- Column keys renamed: `is_primary` → `is_primary_key`, `is_mandatory` → `is_not_null`, `old` → `old_name`, `in` (a tuple) → `allowed_values` (a list). `unique` is a list of column lists (`"code,type|code,slug"` → `[["code", "type"], ["code", "slug"]]`), `index` a list of texts (`"btree(a,b)|gin(c)"` → `["btree(a,b)", "gin(c)"]`).
- Column access: `is_private_read_blocked: True` → `"read_blocked": ["private"]`; `config_column_read_blocked` → `"read_blocked": ["my", "public", "private", "admin"]` on each column (Atom's: `users.password`, `users.totp_secret`, `users.totp_recovery`, `api_key.key_hash`, `webhook.secret`); `config_column_admin` → `"write_blocked": ["my", "public"]` on each column only an admin may set; `users_access` `my_update_blocked` → `"write_blocked": ["my"]`; `config_column_users_blocked` → `"write_blocked": ["my", "public", "private", "admin"]`; `config_column_ownership_read`, `_update`, `_delete` → `"ownership": ["read", "update", "delete"]` on each owner column (`created_by_id` needs none); `config_column_audit_blocked` → nothing (the audit columns are always Atom's).
- `users` lists, flat in `config.py` `# auth`: `users_access` `token` (was `config_column_token_encode`) → `config_users_token_column`, `private_read` (was `config_column_users_private_read`) → `config_users_private_read_column`, `update_alone` (was `config_column_single_update`) → `config_users_update_alone_column`. The whole `# column` section of `config.py` is gone.
- Table keys move to `control` as lists of tables: `public` → `public_create`, `public_read`; `private` → `private_read`; `my` → `my_create`, `my_read`, `my_update`, `my_delete`, `my_delete_all`; `row_lock` → `row_update_disabled`, `row_delete_disabled`; `row_delete_max`, `buffer_limit`, `retention_day` → `{table: number}`. `admin` and `users_delete_skip` are gone (delete them). The schema's top-level `extension` → `control.extension`.
- `control` renamed or moved: `is_truncate_table` → `is_truncate_disabled` (True = `TRUNCATE` blocked, default `True` in **every** database: a database that truncates on purpose, e.g. nightly reloads, sets `"is_truncate_disabled": False` in its own `control`); `is_root_user_create` and `is_root_user_delete_disabled` → `config_is_root_user`; `is_log_users_password` → `config_is_users_password_log`; `is_log_users_delete` → `config_is_users_delete_log`; `is_totp_clear` → `config_is_totp_clear` (`# totp`).
- `config_column_regex` → `regex` and `regex_message` on each column (Atom's `username`, `password`, `email_secondary`, `mobile_secondary` are on `users`). Code that passed `config_column_regex=app_state.config_column_regex` passes `app_state.func_column_regex(app_state=app_state, table=<table>, connection=<db>)`. Before deploying, check that every existing value matches its column's `regex`: the database adds it as a `CHECK`.
- Function parameters named after removed settings are renamed: `config_column_read_blocked=` → `read_blocked=` (`func_postgres_read`, `func_postgres_read_sql`, `func_postgres_read_group`, `func_postgres_read_export`, `func_postgres_where_build`, `func_postgres_relation`, `func_postgres_table_column_groupby_read`, `func_postgres_table_column_distinct_read`; pass `app_state.func_object_read_blocked(app_state=app_state, table=<table>, group=<group>)`, or `[]`), `config_column_regex=` → `column_regex=` (`func_postgres_create`, `func_postgres_update`, `func_user_create`, `func_user_update`, `func_user_password_set`, `func_regex_check`), `config_column_token_encode=` → `token_column=` (`func_token_encode`, `func_api_key_decode`, `func_auth_login_finish`, `func_auth_login_totp`). A call with the old keyword fails with `TypeError: unexpected keyword argument`.
- The user functions' parameters too: `func_user_update` / `func_user_update_check` take `update_alone_column`, `write_blocked_all` (refused for everyone) and `write_blocked_my` (refused in the user's own update) instead of `config_column_single_update`, `config_column_users_blocked`, `config_column_users_my_blocked`; `func_postgres_import` takes `user_id` instead of `created_by_id`.
- `config_api` `cache` and `rate_limit` take only their dict (`{"mode", "ttl_sec", "is_per_user"}`, `{"mode", "limit", "window_sec"}`): the list form, `is_user_cache`, and the old keys `api_cache_sec` / `api_ratelimiting_times_sec` stop startup. `func_middleware_api_cache` and `func_middleware_check_ratelimiter` lose their `api_cache_sec` / `api_ratelimiting_times_sec` arguments.
- A project's `control` access lists must keep Atom's tables (`[*base_config_postgres_schema_master["control"]["my_read"], "task"]`); startup names a dropped one. A table moved to another database (`log_api`) may leave master's lists.

**What changed:**

- **Who enforces each key.** `config.md` gives every schema key an "Enforced by": structure, database rule (holds even against raw SQL), API rule (only through Atom's routes), both (`regex`), or script (`retention_day`). Naming: `_disabled` is enforced by the database, `_blocked` by Atom's routes.
- **One gate for the table routes.** `func_object_access` (`function/object.py`) checks, for `/public`, `/private`, `/my`, `/admin` object and table-column routes and CSV import: the table (and every joined table) is in the group's `control` access list (admin: any table of the schema), else 403 naming what to add; for `/my`, `ownership_column` is `created_by_id` or a column whose `ownership` lists the action; on create and update, no audit column and no column `write_blocked` for the group (400); on read, it returns the group's `read_blocked` columns. Project routes are free; the SQL runners are not affected.
- **Audit columns are always Atom's.** `created_at` (database default), `created_by_id` (token, on create; always the owner), `updated_at` (trigger), `updated_by_id` (token, on update), `deleted_at` (database clock, on soft delete) and `deleted_by_id` (token, on soft delete): any request that sends one gets 400, `/my` and `/public` included (`AUDIT_COLUMNS`).
- **Soft delete and restore.** `/admin/object-delete?mode=soft|restore` (body `table`, `ids`), `/my/object-delete?mode=soft` (own rows), `/admin/user-delete?mode=soft|restore&id=`, `/my/user-delete?mode=soft` (own account). Soft sets `deleted_at = now()` and `deleted_by_id` = the token's user; restore sets `deleted_at` back to `NULL`. The default mode stays `hard`.
- **`control` is checked whole.** Startup refuses an unknown key, a name that is not a table of the schema, `users` in any write access list, `row_update_disabled` on `users`, `otp`, `script_run` or `queue_job`, and `retention_day` on `users`, on a table in `row_delete_disabled` or `row_delete_max`, or without `created_at`.
- **Login users live in `master` only:** the users setup (admin user, root delete guard, password and delete logs, two-factor clear) runs only on `master`, switched by the flat settings `config_is_root_user`, `config_is_users_password_log`, `config_is_users_delete_log` and `config_is_totp_clear`; a `users` table in another database is a plain table. `config_is_users_delete_log` off means deleted users' data is never cleaned (the users-delete worker takes its tasks from `log_users_delete`). `func_postgres_schema_init` and `func_postgres_schema_plan` take `database` (default `master`). See [database.md](docs/database.md#master-holds-auth-other-databases-hold-data).
- **Format rules per column.** A column's `regex` is checked by the API on every create and update (with `regex_message` as the error, default `<column>: invalid format`) and enforced by the database as a `CHECK`. `users.password` is checked by the API only, before it is hashed. Startup builds `cache_column_regex` (`{database: {table: {column: [pattern, message]}}}`); `func_column_regex` gives one table's rules.
- **Read replicas need only their `.env` line.** A database without its own `config_postgres_schema_<name>` follows master's rules (access lists, column rules, buffer limits, regex: `func_postgres_rule_database`), so `?connection=replica1` reads what master allows. The writes a read makes (mark-as-read, `last_active_at`) go to master. `/my/profile` and `/private/user-read` take master or a replica of it; a database with its own schema gets 400 `users live in master` (`func_check_connection_master`).
- **Admin writes any table of the schema:** `/admin/object-create` and `/admin/object-update` set `created_by_id` / `updated_by_id` only when the table has them (a TimescaleDB table without them can be written); `/my` and `/public` still need them. CSV import sets `updated_by_id` on updated rows and checks access for its own action.
- **`/private/user-read` hides `read_blocked` private columns** even when a project lists one in `config_users_private_read_column`.
- **Atom's `sql` is empty:** every trigger Atom adds has a switch in `control` or a flat setting; `sql` is kept for the project's own SQL.

## [23.1.0] - 2026-11-27

- **Every role may log in by default:** `config_login_allowed_roles` is `["*"]` (was roles 1 to 20), so any role works with no setting; a project limits login with a list, e.g. `[1, 2]`. Startup takes only `["*"]` or a list of role numbers. `func_role_allowed_values` turns `["*"]` into "any role" for the login routes.

## [23.0.1] - 2026-11-27

- **`readme.md` is now `README.md`,** the conventional name. Sync renames a project's `readme.md` with `git mv` (Git keeps its history and the new case, on macOS too), then writes Atom's; the `.gitignore` line is `!README.md`. The `readme.md` in each `*_extend` folder stays.

## [23.0.0] - 2026-11-27

**Upgrade (projects must change):** each table in `config_postgres_schema_<name>` is an object: `"task": {"my": ["create", "read"], "admin": ["create", "read", "update", "delete"], "column": [...]}` (the old column list goes in `column`). Move each removed setting onto its table: `config_table_public_create_allowed`, `_public_read_allowed` → `"public"`; `config_table_private_read_allowed` → `"private"`; `config_table_my_create_blocked`, `_my_read_blocked`, `_my_delete_all_allowed` → `"my"`; `config_table_write_blocked` → `"admin": ["read"]`; `config_table_exclude_from_users_delete` → `"users_delete_skip": True`; `config_buffer_limit_default`, `config_buffer_limit_<table>` → `"buffer_limit"`; `config_retention_day_table_<table>` → `"retention_day"`; `control.table_row_update_disable`, `table_row_delete_disable`, `table_row_delete_disable_bulk` → `"row_lock"`, `"row_delete_max"`; `config_column_int_mapping` → `"int_mapping"` on each column, with role labels in `config_users_role_label` (`{**base_config_users_role_label, 2: "User"}`); `config_column_private_read_blocked` → `"is_private_read_blocked": True` on the column; `config_postgres_db_log_api` is gone (the database whose schema has `log_api` gets the logs). Pages read labels from `/info` `int_mapping.<db>.<table>.<column>` (was `config_column_int_mapping.<table>.<column>`). Startup names the replacement for every removed setting.

- **The schema is each table's blueprint.** A table carries who may do what through Atom's object routes (`public`, `private`, `my`, `admin`: lists of actions), its database guards (`row_lock`, `row_delete_max`), `users_delete_skip`, `buffer_limit` and `retention_day`; a column carries its labels (`int_mapping`) and `is_private_read_blocked`. Only `column` is required. These keys never change the database; startup refuses an unknown key or an action a route group does not have.
- **Closed unless listed.** A table, or an action, its schema does not list is refused by every object route with 403 (`my delete not allowed for table: task (add "delete" to "my" of task in config_postgres_schema_master)`), relation reads included, on whichever database the request uses (`?connection=`). The `*` wildcard is gone. `users` may list only reads (its rows are written by the user routes); `/admin/postgres-import` still imports users.
- **Every database works the same.** A second database's tables take the same keys, so access, labels, buffers and retention are per database with no suffixed settings. `/info` returns `int_mapping` by database; `users.permissions` labels come from `config_api` (each route with `user_check_permission`: its path), so projects no longer label ids.
- **Retention for any table.** `script.postgres_cleanup` deletes rows older than a table's `retention_day` in every database (steps `<db>.<table>`; found by `(tableoid, ctid)`, so tables without id and partitioned ones work); Atom's defaults stay (otp 1, log_api 7, script_run 90 days). `func_table_retention_cleanup` replaces `func_otp_cleanup`, `func_log_api_cleanup` and `func_script_run_cleanup`.
- **Schema isolation.** Atom's triggers go only on the tables of that database's schema (a table the project manages itself is left alone), and the root user and users triggers only where the schema has `users`. The users-delete worker only touches tables in `config_postgres_schema_master` without `users_delete_skip`.

## [22.1.0] - 2026-11-27

- **Admin routes may use a role instead:** startup no longer requires `user_check_permission` on an `/admin/*` route; it requires a permission or a role check (either), so none opens to every logged-in user. Atom's admin routes keep the permission (granted per user); a project may open one to a whole role in `config_extend.py`, e.g. `"user_check_role": {"mode": "token", "roles": [1, 2]}` without `user_check_permission` (keep role 1 so root still gets in). A role suits read-only admin routes; write routes stay per-user ids, or a narrow project route for a whole role ([docs/auth-permission.md](docs/auth-permission.md#admin-routes-one-id-each)).

## [22.0.0] - 2026-11-27

**Upgrade (projects must change):** the `/permission/*` routes are gone; a user is granted the id of the `/admin/*` route instead. A page that called `/permission/object-update`, `-delete`, `-read`, `-create` or `/permission/user-create`, `-update` calls the same `/admin/*` route (`/admin/object-delete` takes `table` in the body: `{"table", "ids"}`). Remove `config_permission_table`, `config_permission_user_roles` and `config_permission_user_column_blocked` from `config_extend.py` (startup stops while one is set). In the data, replace the old ids in `users.permissions` with the admin route ids: 61 → 69 (`/admin/user-create`), 62 → 70 (`/admin/user-update`), a table's update id → 66 (`/admin/object-update`), its delete id → 72 (`/admin/object-delete`), its read id → 67 (`/admin/object-read`); users log in again.

- **One permission rule: the route's id.** `user_check_permission` takes only `{"mode": "token" | "realtime"}` and checks the route's own `config_api` id in `users.permissions`; no `action`, no table map. Every `/admin/*` route uses it instead of `user_check_role` role 1 (startup refuses an admin route without it), so a role 1 user without the ids is refused, and any user granted an admin id may call that route. Admin writes check it live (`realtime`), so a revoked id stops the next request. Each admin id is labelled with its path in `config_column_int_mapping["users"]["permissions"]`. A grant is the whole route: `/admin/user-update` changes any user, `role` and `permissions` included, so grant it only to people trusted as admin ([docs/auth-permission.md](docs/auth-permission.md)).
- **Root's permissions at every start:** `func_root_user_permissions_sync` sets user 1's `permissions` to every `/admin/*` route id (one `UPDATE`, only when they differ), outside schema init, so it also runs with `config_is_postgres_schema_init` off.
- **Removed:** `router/permission.py` (`/permission/object-create`, `-read`, `-read-export`, `-update`, `-delete`, `/permission/user-create`, `-update`), `config_permission_table`, `config_permission_user_roles`, `config_permission_user_column_blocked`, `func_check_permission_user_role`. `/admin/user-create` refuses the same columns as before at creation (`config_column_users_my_blocked`, `config_column_single_update`, `config_column_users_blocked`).
- **Fewer settings: webhook timing is fixed.** `config_webhook_timeout_sec` (10), `config_webhook_retry_max` (8), `config_webhook_retry_wait_sec` (60, doubled each retry), `config_webhook_poll_sec` (5) and `config_webhook_verify_tolerance_sec` (300) are gone; their values are now the defaults of the webhook functions. `config_webhook_is_active` and `config_webhook_verify_scheme` stay. Startup stops if `config_extend.py`, `.env` or the environment still sets one of the five, so a value is never silently ignored ([docs/webhook.md](docs/webhook.md)).
- **Fewer settings: two internal timers are fixed.** `config_inmemory_cache_cleanup_auto_sec` (expired cache entries swept every 300 s) and `config_schedule_check_sec` (scheduled scripts checked every 600 s) are gone, with the same startup check. Settings a project, its host or its security policy may need to change stay.

## [21.2.0] - 2026-11-27

- **pgweb: Download in more formats.** The query runner's **Download** (every row, no row limit) saves **CSV**, **SQL dump (COPY)** (a psql script as `pg_dump` writes it: `CREATE TABLE`, then `COPY ... FROM stdin` with PostgreSQL's own rows; `psql -d <db> -f file.sql` loads it into another database, 2 million rows in about 4 s), **SQL INSERTs** (500 rows a statement, for any SQL client) or **JSON Lines**, any of them gzipped in the browser. The SQL formats take the table to load into (the query's first `FROM` table by default) and an optional `CREATE TABLE` from the result's columns and types. `/pgweb` `stream` takes `file_format` (`csv`, `copy`, `insert`, `jsonl`), `table_name` and `is_create` ([docs/admin.md](docs/admin.md)).
- **pgweb: query results look like tables.** A result is a card headed "Query result" with its rows and time under the title and a download icon (CSV, JSON or XML) on the right, in place of the bar's message and Download result button; and the row panel opens beside it on the first row (click a row or use ↑/↓). The panel's line under its title is "Row n of N" for every table, keyed or not, and every result.
- **pgweb: sidebar as a card.** The tabs, then one card with the list and a footer holding the count and the Search box; a new connection opens on Tables. The filter dialog combines conditions with **AND** or **OR**; Disconnect's confirm button is red; no grey lines between the cards.

## [21.1.0] - 2026-11-27

- **pgweb: filters with several conditions.** The Filter rows dialog shows rows that match **all** (AND) or **any** (OR) of up to 10 conditions (a searchable column, an operator that fits its type, a value). `/pgweb` `rows` takes `filters` (a list of `{col, op, value}`) and `filter_join` (`and` or `or`) in place of `filter_col`, `filter_op` and `filter_value`; columns are checked against the table, operators come from a fixed list and values go as parameters. The header's filter icon is blue while a filter is on and a red clear icon removes it ([docs/admin.md](docs/admin.md)).
- **pgweb: query results never outgrow the browser.** The query runner shows at most 10,000 rows or 16 MB of data, whichever comes first (`{"truncated": true, "limit": "rows" | "size"}`). **Download** (before Execute) streams every row to a CSV file without showing it; **Download result** saves the rows shown as CSV, JSON or XML. **Reset** sits after it and turns red when there is something to reset.
- **pgweb: a new layout.** Every view is cards on a grey backdrop: the rows grid and the row panel (always open, first row selected) with matching header bands, the detail tabs, Database info and Server health. The grid card's header holds the rows in view and the table's size (PostgreSQL's estimate of the whole table on hover), then page size and pages, then refresh, download, add, filter and clear. Dialogs have two widths (480 px for messages, 560 px for forms); every dropdown has one chevron.
- **pgweb: sidebar.** Search, then one segmented control for **Tables**, **Views**, **Mat** and **SQL**, with the list's count in a footer. **SQL** opens the query runner beside a history of the queries that ran successfully (this browser only, per database, the last 50; a click loads one without running it; delete one or all).
- **pgweb: the field window** shows every field's size in its header in one format (characters, items, bytes) and is a little smaller.
- **Fix: pgweb's slow `LIKE` note.** A `%text%` filter taking 100 ms or more failed with "el is not a function" instead of offering the trigram index.
- **Dependencies:** the python group bumped (FastAPI 0.162.7, google-genai 3.3.0, OpenAI 3.51.0, Sentry 2.75.0, PostHog 7.91.1, aio-pika 10.2.3, pyodbc 5.5.0, Ruff 0.17.5, coverage 7.17.3).

## [21.0.1] - 2026-11-26

- **pgweb is faster.** It now runs a query in one round trip, where it used to take about seven, and PostgreSQL can use parallel workers again. Read-only mode runs on a second pool, read-only by default. The CSV download comes from PostgreSQL's `COPY`, with values in PostgreSQL's text format: arrays `{a,b}`, booleans `t`/`f`. On an Azure database a query takes 75 ms instead of 516 ms. Locally, a CSV of 1,000,000 rows takes 1.5 s instead of 11.1 s. The session reset after typed SQL (pgweb, the admin query runners, exports) now runs after the response is sent ([docs/performance.md](docs/performance.md)).

## [21.0.0] - 2026-11-26

**Upgrade (projects must change):** the retention settings are renamed; rename them in `config_extend.py` and `.env` (an old name stops startup with its new name).

| Before | After |
|---|---|
| `config_retention_day_otp` | `config_retention_day_table_otp` |
| `config_retention_day_log_api` | `config_retention_day_table_log_api` |
| `config_retention_day_script_run` | `config_retention_day_table_script_run` |
| `config_retention_day_users_delete` | `config_retention_day_user_soft_deleted` |

- **Explicit names:** `config_retention_day_table_<table>` deletes that table's rows older than N days; `config_retention_day_user_soft_deleted` is the days before a soft-deleted user's data is purged from every table.

## [20.0.0] - 2026-11-26

**Upgrade (projects must change):** `config_postgres` is now `config_postgres_schema_master`. In `config_extend.py`, rename the import (`from config import config_postgres_schema_master as base_config_postgres_schema_master`), the variable and every `base_config_postgres` use; code that read `app_state.config_postgres` reads `app_state.config_postgres_schema_master`. `.env` `config_postgres_schema_lock_timeout_sec` becomes `config_postgres_lock_timeout_sec`. A project with `config_postgres_db_log_api` other than `master` moves `log_api` into that database's schema ([docs/database.md](docs/database.md#5-api-logging--telemetry-log_api)).

- **A schema per database:** `config_postgres_schema_<name>` in `config_extend.py` is applied at startup to the database of `config_postgres_url_<name>` (extensions, tables, indexes, checks, triggers, `sql`), master first, with the same lock, lock timeout and check mode as master. That database gets exactly what its schema lists, nothing of Atom's. Startup stops when a schema names a database without a URL, or when API logging is on and `log_api` is not in the schema of `config_postgres_db_log_api`'s database, or is in another one too (before, Atom created `log_api` there on its own). `script.postgres_schema_plan` plans every database (`--db <name>` for one) ([docs/database.md](docs/database.md#2-declarative-schema-management)).
- **`id` is optional:** a table may have `id`, a primary key over several columns (`is_primary` on each, such as `device` and `time` for a TimescaleDB hypertable) or none; a column named `id` is an integer. On a table without `id`, create and read work (read with an `order`), while update, delete and relation fetch answer 400 `table '<name>' has no id: ... needs one` before any SQL, and a read without `order` answers 400 `table has no id: pass order`.
- **TimescaleDB in config:** the guide now defines the time-series database as `config_postgres_schema_<name>`: tables in `table`, hypertables, compression, policies and rollups in `sql`; no separate schema file to run by hand ([docs/timescaledb.md](docs/timescaledb.md)).

## [19.5.1] - 2026-11-26

- **Docs: `users.permissions` holds only route and `config_permission_table` ids.** Any other access a project needs, such as which rows a user may see (countries, companies, branches), goes in its own admin-only `users` column read on each request, never as made-up ids in `permissions`, whose numbering it shares with the routes ([docs/auth-permission.md](docs/auth-permission.md), AGENTS.md Rules).

## [19.5.0] - 2026-11-26

- **Writes on any database:** every generic write route (object create, update, delete and delete-all) checks its columns against, and writes to, the database `?connection=` names once the route has `"is_connection_param": True`; before, the checks read master's schema. Atom flags `/admin/object-create`, `/admin/object-update` and `/admin/object-delete`; a project flags the others in `config_extend.py`. The route's flag and the database user's own rights decide where a write may go, so give replicas and reporting databases a read-only user ([docs/database.md](docs/database.md#picking-a-database-per-request-connectionname)).
- **The create buffer works on any database:** buffered rows keep their database and every flush (the timer, a full buffer, `/admin/sync`, shutdown) writes each database's rows through its own pool; before, they were always written to master. A database without a pool, or a failed insert, keeps its rows and the others are still written. `config_postgres_buffer_flush_auto_sec_<name>` sets one database's interval (for example 2 s for device data). The Monitor page lists each buffer with its database.
- **`func_postgres_create` for time-series and webhooks:** `connection` (the database name its pool belongs to, kept by buffered rows), `on_conflict="nothing"` (`ON CONFLICT DO NOTHING`: a duplicate is skipped, never fails a batch), and `RETURNING id` only when the table has an `id` column, so a hypertable keyed on device and time can be written and buffered.
- **Queued jobs on any database:** a create or update sent with `queue=` carries its database; consumers open that database's pool (any `config_postgres_url_<name>` in their environment) on its first job.
- **Callers that can't sign:** route keys `ip_allow` (addresses or CIDR ranges) and `token_verify` (a shared secret in a header, or in a query value whose name contains `token`), checked before the body is read: 403 otherwise. For device and IoT clouds that push without a signature; `webhook_verify` stays the choice for senders that sign ([docs/webhook.md](docs/webhook.md#senders-that-cant-sign)).
- **`/permission/object-read` and `/permission/object-read-export` take `?connection=`,** like the other read routes.
- **Fix:** `/my/object-read` on another database marked the messages it returned as read on master; it now marks them on the database it read.
- **TimescaleDB guide:** taking points from a device webhook (buffered, per-database interval, duplicates, backfill) and what to use on the Apache edition some managed services ship (scheduled `drop_chunks`, rollup tables refreshed on a schedule) ([docs/timescaledb.md](docs/timescaledb.md)).
- Internal: `func_postgres_buffer_flush_all(app_state, connections=None)` and `func_postgres_buffer_flush_periodic_task(app_state)` take no pools any more (they use `client_postgres_dict`); `func_consumer_run` takes `postgres_url_dict`.

## [19.4.2] - 2026-11-23

- **`/page/atom` rebuilt as a universe:** the page scrolls naturally while one sky of particles behind it travels from shape to shape: a newborn star ("Every app begins with an atom"), an atom, a galaxy of features, a warp of speed, a world inside five rings of checks, five ways to sign in joined to one account, one Atom feeding many apps, and the star again. Only the words of each idea, no buttons, dots or icons; one GitHub link, on the first screen. Always dark; still and complete when the visitor asks for reduced motion.

## [19.4.1] - 2026-11-23

- **Readme docs table:** each doc's line says a little more about what it covers.

## [19.4.0] - 2026-11-23

- **Vector search (pgvector):** a `vector(N)` column with an `hnsw` index stores an embedding per row (written as a list of numbers); every read route then takes `filter=["embedding <=> [0.12,-0.4,...]"]` with `order=embedding` (closest first by cosine distance, paged after a cursor). A vector column is left out of `column=*` and exports, and returned as a list when named. Atom makes no embeddings and none of its own tables has one ([docs/crud-vector.md](docs/crud-vector.md)).
- **Every extension is optional:** `vector` joins `config_postgres` `extension`; at startup an extension the server lacks or the user may not install is skipped with a warning (before, only a missing privilege was), and a column that needs a missing one (`vector`, `geography`, `geometry`) stops startup naming the column. The schema plan and check treat installing an extension as routine.

## [19.3.0] - 2026-11-22

- **Full-text search:** a table gets a generated `tsvector` column from its text columns (with weights) and a GIN index; every read route then takes `filter=["search @@ printer working -toner"]` (words in any order, word forms, `"phrases"`, `-excluded`, `or`, in the column's own language) and `order=search desc` (best match first, paged after a cursor). The column is never returned or exported. Atom's `ticket` table has one (title and description), added at the next start. Existing filters are unchanged ([docs/crud-search.md](docs/crud-search.md)).
- **Generated columns:** `"generated": "<SQL expression>"` on any `config_postgres` column (`GENERATED ALWAYS AS (...) STORED`), rebuilt when the expression changes; GIN indexes accept `tsvector` ([docs/config.md](docs/config.md)).

## [19.2.0] - 2026-11-21

- **Forgot password and invites:** `POST /public/password-set {role, email or mobile, otp, password}` sets a new password with the code from `/public/otp-send-email` or `-mobile`, for the user with that email or mobile and role (password rules, hashed, logged; the code works once; 5 a minute). An invite is the same route: an admin creates the user as today with a password nobody is told, sets their email, and the person sets their own. Role 1 and deleted or deactivated users are refused; without the code, nothing tells whether an account exists. Nothing existing changes ([docs/auth.md](docs/auth.md#forgot-password-and-invites)).

## [19.1.0] - 2026-11-21

- **A page about Atom for everyone:** `/page/atom` explains Atom in plain words, with no login. About 2,000 particles take the shape of what the visitor looks at: they spell Atom, spin as an atom, become each feature's icon, streak for speed, become each of the five checks a request passes (pick a visitor and watch), become the Google or Microsoft logo for sign-in, form the built-in pages, carry one update to every app, and end as a star for the GitHub repository. The pointer pushes them aside. Dark and light, works on a phone, calm when the visitor asks for reduced motion, no outside scripts or fonts, and no call to the server ([docs/admin.md](docs/admin.md)).
- **Readme docs as a table:** every doc with one short line.
- **Fix:** `docs/queue.md` named Celery's setting `config_celery_broker_url`; it is `config_celery_url`.

## [19.0.0] - 2026-11-21

**Upgrade (projects must change):** Google login is now one OIDC provider. A page that called `/auth/login-google {"google_token", "role"}` calls `/auth/login-oidc {"provider": "google", "id_token", "role"}`; `.env` `config_google_login_client_id=<id>` becomes `config_oidc_provider={"google": {"issuer": ["https://accounts.google.com", "accounts.google.com"], "client_id": "<id>"}}`. Existing Google users keep their accounts: `users.google_login_id` is renamed to `oidc_google` at startup with its data. `google_login_metadata` is no longer used (Atom keeps columns it no longer lists; drop it with `ALTER TABLE users DROP COLUMN IF EXISTS google_login_metadata;` when you wish). Projects whose pages never called `/auth/login-google` change nothing.

- **Single sign-on with any OIDC provider:** Google, Microsoft Entra ID, Okta, Auth0, Keycloak, Cognito, Apple and any OpenID Connect provider through one route, `POST /auth/login-oidc {provider, id_token, role, nonce?}`. Each provider is one entry in `config_oidc_provider` (`issuer`, `client_id`, optional `jwks_uri`, `tenants` for Microsoft multi-tenant, `link_email`), checked at startup, and gets its users column `oidc_<name>` holding only the provider's `sub` (unique per role). Atom checks the token's signature against the provider's published keys (cached an hour), `aud`, `iss`, tenant, `exp` and `nonce`; it finds the user by `sub`, else links the user with the same trusted email and role (so one person reaches one user from email OTP, Google and Microsoft), else creates one under the signup rules; 2FA still applies. `/info` lists the providers for pages. `google-auth` is no longer pinned in `requirements.txt` (PyJWT does the check) ([docs/auth-oidc.md](docs/auth-oidc.md)).
- **Auth docs split by feature:** [auth.md](docs/auth.md) keeps users, logins, tokens and root, with a table of the others: [auth-permission.md](docs/auth-permission.md), [auth-api-key.md](docs/auth-api-key.md), [auth-totp.md](docs/auth-totp.md), [auth-oidc.md](docs/auth-oidc.md).

## [18.11.0] - 2026-11-21

- **Tickets' detail works like a task tracker's task detail** (its code went out with the 18.10.0 commit; noted here): the header buttons in the task tracker's order (Edit, Delete, Copy link, Duplicate, Refresh, Close); **Edit ticket** opens over the detail in the Add ticket layout, with Status too, and saves only what changed (ticket update, 121); **Copy link** copies `/page/ticket?ticket_id=<id>`, which opens only that ticket; **Duplicate** opens Add ticket filled from the ticket; "Created at" and "Updated at", a line under the description's title, "-" for an empty description, and the toast "Ticket ID copied".
- **Avatar spacing:** in Atom's pages the avatar sits 16px from the header's last button, as in the apps.

## [18.10.0] - 2026-11-21

- **`/info` says whether 2FA is available:** `is_totp_enabled` is `true` when the app has `config_totp_encryption_key`, so a page shows its Two-factor row only where it can work; the user's own state stays `totp_enabled_at` in `/my/profile` ([docs/auth.md](docs/auth-totp.md#what-a-page-reads)).

## [18.9.0] - 2026-11-21

- **Two-factor authentication (TOTP), optional per user:** a user turns it on with `/my/totp-setup` (secret and `otpauth://` link for the QR code) and `/my/totp-enable` (a code from any authenticator app; returns 10 one-time recovery codes once), and off with `/my/totp-disable` (a code). Every `/auth/login-*` then answers `{"mfa_required": true, "mfa_token"}` instead of tokens, and the new `/auth/login-totp` (`mfa_token` and a code or recovery code, 5 tries a minute) gives the tokens; users without 2FA log in exactly as before. New `users` columns `totp_secret` (AES-GCM encrypted, bound to the user), `totp_enabled_at`, `totp_last_step` (a code works once) and `totp_recovery` (hashed); an admin resets a user with `/admin/user-update {"totp_enabled_at": null}`. Off for the app until `config_totp_encryption_key` is set in `.env`; `config_totp_issuer` names the app in the authenticator. Backend only: pages don't show the code step yet. `cryptography` is now pinned in `requirements.txt` ([docs/auth.md](docs/auth-totp.md)).
- **`config.py` in standard sections:** settings are grouped by area (app, cors, database, postgres, mssql, query, cache, auth, api_key, otp, totp, profile, log_api, schedule, retention, queue, webhook, blob, email, mobile, ai, aws, azure, msgraph, sftp, monitoring, table, permission, column), then the column dicts, `# schema` (`config_postgres`) and `# api` (`config_api`). Only order and headers changed; every setting keeps its name and value.

## [18.8.1] - 2026-11-21

- **Permissions ✓ looks clickable:** a small bordered button like the copy and edit buttons beside it, with a hover state.

## [18.8.0] - 2026-11-21

- **Permissions at a glance:** Login details in Atom's pages shows Permissions as a ✓ when the user holds any and a ✗ when none; a click on the ✓ opens a small dialog over it with a table of each permission's ID and Name (from `/info` `config_column_int_mapping.users.permissions`, `-` without one).

## [18.7.2] - 2026-11-21

- **Row lists like the apps':** Login details, My profile, Sync and every `Page.kv` dialog in Atom's pages are now a bordered list of rows, an icon and label on the left and the value (with its copy or edit button) on the right, one line between rows, no shaded label column: the same design as the apps built on Atom.

## [18.7.1] - 2026-11-21

- **Key-value rows right-aligned:** in Atom's pages (Login details, My profile and every `Page.kv` dialog) the value and its copy or edit button sit at the right of the row, as in the apps built on Atom.

## [18.7.0] - 2026-11-21

- **Front end: the backend contract only.** `AGENTS.md`, `docs/frontend.md` and `docs/user-management.md` now say only how a page works with Atom: the routes it calls, the login and token flow, storage named after the page, labels and limits from `/info`, cursor lists, streamed export and scale, plus Atom's own pages as reference code. The look and layout (account menu items and order, Settings, toasts, dialogs, palette, sizes, header and navigation, words, User management's columns and menus) are each project's own, kept in its `docs_extend/`. `script.check`'s standard no longer scores the account menu, Settings or CSS variables (9 Defaults, was 12). No project change needed.

## [18.6.1] - 2026-11-21

- **Steadier queue test:** the Redis killed-consumer test waits for the job to leave `<channel>_processing` instead of checking the instant the job reports done, so CI no longer fails on that timing.

## [18.6.0] - 2026-11-21

- **Incoming webhook verification:** a route another service calls (Stripe, GitHub, Razorpay, another Atom app) takes `"webhook_verify": {"scheme": "stripe", "secret": "config_webhook_secret_stripe"}` with `"auth": []` in its `config_api` entry; the middleware checks the HMAC-SHA256 signature of the raw body and the timestamp (`config_webhook_verify_tolerance_sec`, 300) before the route runs, answers 401 to a missing, forged or replayed call, gives the route `request.state.webhook`, and replays the body so the route reads it as usual. Schemes are data, not code: `config_webhook_verify_scheme` ships `standard` (Standard Webhooks, so Atom apps receive each other's webhooks), `stripe`, `github`, `shopify` and `razorpay`, and a project adds a provider with one dict (header, prefix or key, encoding, signed bytes, timestamp and id), checked at startup. OpenAPI adds `x-webhook-verify` ([docs/webhook.md](docs/webhook.md#incoming)).

## [18.5.1] - 2026-11-21

- **Webhook tests hold no secret-shaped string:** the integration tests make their signing secret per run, and the unit test's Standard Webhooks spec vector (public, not a key) is split, so GitHub secret scanning no longer reports it as a Stripe webhook secret.

## [18.5.0] - 2026-11-21

- **Outgoing webhooks:** Atom tells other systems when something happens, with a signed POST in the [Standard Webhooks](https://www.standardwebhooks.com) format (`webhook-id`, `webhook-timestamp`, `webhook-signature: v1,<HMAC-SHA256>`). An admin subscribes a URL to events with the new route `/admin/webhook-create` (it returns the `whsec_` signing secret once); a project's code calls `app_state.func_webhook_send(client_postgres=conn, event="shipment.delivered", data={...})`, which queues one delivery per active subscriber as a `queue_job` row on channel `channel_webhook`, in the caller's transaction (a rollback sends nothing). With `config_webhook_is_active` on (off by default), each app worker delivers them (`FOR UPDATE SKIP LOCKED`, never twice at once), retries a failure after 60 s doubled each time, and keeps it as failed with its error after 8 retries (`config_webhook_timeout_sec`, `config_webhook_retry_max`, `config_webhook_retry_wait_sec`, `config_webhook_poll_sec`). New table `webhook`; the URL must be `https` to a public address, checked at creation and before every delivery; `secret` joins `config_column_read_blocked`. Webhooks are listed, paused and deleted through the generic admin routes ([docs/webhook.md](docs/webhook.md)).

## [18.4.0] - 2026-11-21

- **Ticket statuses for support:** New, In Progress, Blocked (stuck inside the company), Waiting (on the customer), Done. Only the labels of 1 (was To Do) and 4 (was Review) change; codes, colours and `closed_at` on Done stay, so no data changes.

## [18.3.1] - 2026-11-20

- **Tickets page:** Add ticket's fields have no placeholders and no Markdown hint, as in a task tracker's Add task (formatting still shows in the ticket).

## [18.3.0] - 2026-11-20

- **Login details in two groups, with the ID:** the account menu's Login details now shows **Sign in** (Username with copy, Password with its pencil) and **Account** (ID, the `users` id User management shows, with a copy button and the toast "ID copied"; Role; Permissions), each a small caption (`.kv-group`) over its own row list, on every Atom page with a login. A suggestion for a project's pages too ([docs/frontend.md](docs/frontend.md#header-and-account)).

## [18.2.0] - 2026-11-20

- **Honeypot on public create:** `/public/object-create` refuses a row whose hidden `website` field has a value (only bots fill it) and drops the field when empty (`config_public_create_honeypot`, `None` turns it off). A project's public form adds the hidden field ([docs/crud.md](docs/crud.md#tickets-a-small-support-desk-in-every-project)).
- **Ticket statuses as in a task tracker:** To Do, In Progress, Blocked, Review, Done (from Open, In Progress, Closed). `closed_at` is now set when a ticket becomes Done (5). A project with tickets moves its Closed ones (3) to Done before or right after syncing: `UPDATE ticket SET status = 5 WHERE status = 3` (inside a transaction with `ALTER TABLE ticket DISABLE TRIGGER ticket_closed_at` and `ENABLE` after, to keep their `closed_at`).
- **Add ticket is the customer's ticket:** the Tickets page's Add ticket now sends `/public/object-create` without the agent's token, so `created_by_id` stays empty and the ticket shows as Public, like one from the customer's form (before, it carried the agent's id and read as "Logged in (agent)"). The form, laid out like a task tracker's Add task (a card for the title and description, a card for type, priority and the customer's contact), says so in its header, needs an email or mobile to reply to, and opens the new ticket.

## [18.1.1] - 2026-11-20

- **Tickets board on one row:** every status column stays side by side at any width (at least 200px each); a narrow screen scrolls the board sideways instead of stacking the columns.

## [18.1.0] - 2026-11-20

- **Tickets, a small support desk:** customers send tickets from a project's form (`/my/object-create` logged in, `/public/object-create` without a login), with their `name`, `email` and `mobile` kept on the ticket; `ticket` gets `priority` (Low, Normal, High), `closed_at` (set by a trigger when the status becomes Closed) and three statuses, Open, In Progress, Closed (from 18.0.0's five; no project had tickets yet). The 18.0.0 column `reply` is no longer used (Atom keeps columns it doesn't manage; it stays empty) ([docs/crud.md](docs/crud.md#tickets-a-small-support-desk-in-every-project)).
- **Ticket comments:** a new table `ticket_comment`, the team's notes on a ticket in Markdown, with its own permissions (create 123, read 124, update 125 and delete 126 anyone's; an author edits and deletes their own through `/my`); deleting a ticket deletes its comments. `/my/object-create` refuses `ticket_comment`.
- **The Tickets page, in the apps' look:** a board (Open, In Progress, Closed; drag a card to change its status) or a table, filters (status, priority, type, source, created) and a search (title, name, email, mobile, ID), the ticket detail with the contact and the comments, Add ticket, CSV export. Ticket read (120) opens it: any other user is told "Tickets access is unavailable.". Built for millions of tickets: one statement for the board's first pages, cursor paging everywhere, no counts, an index for every filter and search.
- **`/permission/object-read` reads a board:** `group_column` and `group_values` (the first page of each value in one statement), as `/private/object-read`.

## [18.0.0] - 2026-11-20

**Upgrade (projects must change):** `config_permission_table_write_allowed` is replaced by `config_permission_table`, one permission id per table and action: `config_permission_table_write_allowed = ["task"]` becomes `config_permission_table = {**base_config_permission_table, "task": {"update": 211, "delete": 212}}` (`from config import config_permission_table as base_config_permission_table`), each id labelled in `config_column_int_mapping["users"]["permissions"]`, from 200 and used by no route. Permissions 59 and 60 grant nothing any more: move each user holding them to the new ids (`/admin/user-update`, `permissions`), and drop 59 and 60 from every user (they are no longer labelled, so an update that keeps them is refused). `/permission/object-delete` takes `table` in the query (`?table=task`, body `{"ids": [...]}`). Startup names the old setting.

- **Object permissions per table and action:** `/permission/object-create`, `/permission/object-read`, `/permission/object-read-export` (new), `/permission/object-update` and `/permission/object-delete` check `config_permission_table[table][action]` in the middleware: a user may read tickets without deleting them, or edit one table without another. A table or action not in the map is refused. Startup refuses an unknown action, `users` in the map, an id used twice, used by a route or without a label ([docs/auth.md](docs/auth-permission.md#object-permissions-one-id-per-table-and-action)).
- **Root holds every admin and permission flow:** at each startup root gets every `/admin/*` and `/permission/*` route id with a permission check (86, 61, 62) and every `config_permission_table` id, Atom's and the project's, exactly that list. A project's other permission routes stay for the users it grants.
- **Tickets:** a new Atom table `ticket` (`type` Support, Feedback, Bug; `status` To Do, In Progress, Blocked, Review, Done; `title`, `description`, `email`, `reply`), created from any page with `/my/object-create` or, without login, `/public/object-create` (now rate limited, 10 a minute per caller). The support team works them on the new page `/page/ticket` (any role, with read 120, update 121, delete 122; light, in the apps' navy look): filters, status and reply, delete, CSV export ([docs/crud.md](docs/crud.md#tickets-a-small-support-desk-in-every-project)).

## [17.0.0] - 2026-11-20

**Upgrade (projects must change):** `config_api` entries take `auth` instead of `is_token` (and the 16.9.0 `is_api_key`), in `config_extend.py`: `"is_token": True` → `"auth": ["jwt"]`, `"is_token": False` → `"auth": []`, `"is_api_key": True` → add `"api_key"` (`["jwt", "api_key"]`, or `["api_key"]` for machines only). Startup names any entry still using the old keys. A client sending an API key as `Authorization: ApiKey atk_...` sends `Authorization: Bearer atk_...`.

- **`auth`, one list per route:** the credentials a route accepts, as OpenAPI's per-route security does: `[]` public, `["jwt"]` a JWT access token (people), `["api_key"]` an API key (machines), `["jwt", "api_key"]` either. It replaces the two flags `is_token` and `is_api_key`, so no meaningless mix is possible and a machine-only route can refuse a person's login. A role, permission or user check needs a non-empty `auth` (startup refuses it otherwise; before, it switched the token on silently). A credential the route does not list is 401 (`jwt not allowed on this route`, `api_key not allowed on this route`); none is `authorization missing`. `func_middleware_check_token` is now `func_middleware_check_auth`; `/openapi.json` adds `x-auth` per route.
- **API keys are sent as `Authorization: Bearer atk_...`**, the standard header (GitHub, Stripe, OpenAI); the `atk_` prefix tells a key from a JWT (which starts `eyJ`).
- **API keys use the generic routes:** list keys with `/my/object-read?table=api_key` and revoke them with `/my/object-delete` (or `/admin/object-read`, `/admin/object-delete` for any user's); `/my/api-key-read`, `/my/api-key-delete` and `/admin/api-key-delete` from 16.9.0 are gone, and `/my/api-key-create` is the only key route. The database refuses every `UPDATE` of `api_key` (`table_row_update_disable`), so a key is never edited, and `last_used_at` is dropped (a key's requests are in `log_api` under its owner). `key_hash` joins `config_column_read_blocked`.
- **Docs:** the standard terms (API key, service account, scopes, revocation, rotation) and a partner system sending data through a project route with `"auth": ["api_key"]` ([docs/auth.md](docs/auth-api-key.md)).

## [16.9.0] - 2026-11-20

- **API keys:** scripts and other systems call the API with `Authorization: ApiKey atk_...` instead of a password login. A key is an opaque random string (not a JWT) owned by the user who created it, stored only as its sha256 in the new table `api_key`, and resolved in the middleware to the owner's `request.state.user` (cached per worker for `config_api_key_cache_sec`, 60 s), so role, permission and ownership checks work unchanged. A route accepts keys only with `"is_api_key": True` in its `config_api` entry (none by default); a key may be limited to `scopes` (paths) and `expire_days`. New routes `/my/api-key-create`, `/my/api-key-read`, `/my/api-key-delete`, `/admin/api-key-delete`; new settings `config_api_key_max` (20 keys per user) and `config_api_key_cache_sec`. An unknown or expired key, or a deleted or deactivated owner, is 401 ([docs/auth.md](docs/auth-api-key.md)).

## [16.8.2] - 2026-11-19

- **Shorter placeholders:** the API page's cURL box ("Paste cURL…"), the message box ("Type a message…") and pgweb's saved-connection search ("Search…").

## [16.8.1] - 2026-11-19

- **API page:** a boolean field (in a query, form or JSON body) is a true/false list instead of a text box, and a JSON row switched to `bool` gets the same list; a response object's key/value table gives its values the full width, with the expand button at the right.

## [16.8.0] - 2026-11-19

- **Redis keys start with the app's name:** every response-cache, user-state and rate-limit key now starts with the app's master database name (`shop:cache:api:...`, `shop:ratelimiter:...`), so apps sharing one Redis never read each other's keys; nothing to set. Old unprefixed keys are no longer read and expire on their own (the first requests after the update miss the cache once). Queue channels are unchanged: each app keeps its own `config_redis_url_queue`. Monitor's Redis tab shows the app's prefix ([docs/redis.md](docs/redis.md)).

## [16.7.0] - 2026-11-19

- **Postgres queue, the default:** background jobs need no broker. `?queue=postgres` on `/my/object-create` and `/my/object-update` (or `app_state.func_producer(queue="postgres", client_postgres=...)`) adds a row to the new table `queue_job` and returns its id; `venv/bin/python -m script.consumer_postgres <channel>` runs it. Jobs are taken with `FOR UPDATE SKIP LOCKED` inside a transaction held until the job is finished, so several consumers can share a channel and a killed one leaves nothing stuck; `LISTEN/NOTIFY` wakes consumers at once; retries wait in `run_at`; a job failed after `config_queue_retry_max` retries stays with `status` 2 and its error. Redis, RabbitMQ, Kafka and Celery are unchanged ([docs/queue.md](docs/queue.md)).
- **Rules are checked by code:** `script.check` has a `rules` step that fails a project on: a secret in code or docs, Postgres through anything but asyncpg, `.env` missing from `.gitignore`, a pool or SDK client opened in `function_extend/` or `router_extend/` (scripts may open their own), a role or permission check in `router_extend/` (`config_api` does it). Each break is named with its file and line. The report-only score is now `standard Defaults x/y` (no Rules part).
- **Front end is Defaults only:** `AGENTS.md` and `docs/frontend.md` say plainly that every front-end point is a suggestion a page may follow or not; the two former front-end Rules (standalone page storage and escaping, keeping the login alive) are Defaults. Only how Atom serves pages and the route paths they call stay enforced.

## [16.6.0] - 2026-11-19

- **Monitor: Redis tab:** `/page/monitor` has a Redis tab (`GET /admin/monitor?view=redis`) with one block per `config_redis_url_<name>`, headed by its key name and URL: ping from the server, memory and its limit, keys, hit ratio, ops per second, clients, evictions, eviction policy, version and uptime; read-only, an unreachable one shows its error, and none configured says so ([docs/admin.md](docs/admin.md)).
- **`config_postgres_storage_gb` removed:** Monitor shows only what the servers report. The upgrade check's Disk signal becomes **Data size** (size and growth, marked Info, never an upgrade), since PostgreSQL can't see the disk size; a project that set the key can drop it from `.env` (it is ignored).

## [16.5.3] - 2026-11-19

- **AGENTS.md: agents reuse their work:** the agent's local run lives in its own folder `~/.atom/<project>/` (outside the project, so the developer never sees it), kept between runs instead of removed: `local.env`, the `<project>_agent` database with its test data and seed script, and `notes.md` (Atom version last audited, what changed, what was skipped and why, what to check next). Every run reads it first and keeps it current; anything that no longer matches the code is rebuilt; no `.env` values or production data. Update's later run reads `notes.md` to propose only what drifted.

## [16.5.2] - 2026-11-19

- **AGENTS.md local run is invisible to the developer:** the agent keeps `local.env` and everything its run makes in its own scratch folder outside the project (its scratchpad, else a temporary folder), never in the project's `tmp/`; it names its databases and containers `<project>_agent` (never a developer's own `_local` one), starts the app on a free port with `uvicorn`, and removes it all when done; the developer sees only the result.

## [16.5.1] - 2026-11-19

- **AGENTS.md local run:** a feature that needs another service (Redis, ClickHouse, RabbitMQ, ...) also gets a throwaway local one in `tmp/local.env`, never `.env`'s; everything the run makes stays in `tmp/`, local databases and containers are named `<project>_local` and removed when done ([docs/config.md](docs/config.md#local-run)).

## [16.5.0] - 2026-11-19

- **Local run on a throwaway database:** `ATOM_ENV_FILE=tmp/local.env venv/bin/python main.py` makes the app and Atom's scripts read that file instead of `.env`, so a local run never reaches `.env`'s real databases and services; a name that is not a file stops startup. Three keys are enough: `config_postgres_url_master` of a throwaway local database, `config_root_user_password`, `config_token_secret_key` ([docs/config.md](docs/config.md#local-run)). A script's `# config` now reads `load_dotenv(os.environ.get("ATOM_ENV_FILE", ".env"))`; a project script may switch to the same line.
- **AGENTS.md:** an agent never starts the app or runs a script with `.env`; it runs the app on the local run above and clicks through pages there. This replaces 16.4.1's "back up first", which did not work for large databases.

## [16.4.1] - 2026-11-19

- **AGENTS.md for agents working alone:** Enforced now names `script.check` with import, startup and sync; Work says every database and service in `.env` is real (starting the app applies schema changes to it; never run a script to see if it starts); Verify says a failing check is fixed at its cause, never by skipping or weakening a test, `# noqa`, editing Atom's core or changing `config_api` to suit a page.

## [16.4.0] - 2026-11-19

- **AI query routes run read-only:** `/admin/postgres-query-generator-ai` is now `/admin/postgres-query-ai` and `/admin/clickhouse-query-generator-ai` is now `/admin/clickhouse-query-ai` (same `config_api` ids; functions `func_postgres_query_ai`, `func_clickhouse_query_ai`). New body param `execute` (default `false`): with `true` the generated SQL also runs through the read runner (read-only transaction or `readonly=1`, 30 s timeout, row limit) and the response adds `rows`. A caller of the old path switches to the new one ([docs/database.md](docs/database.md)).
- **`script.check` routes step:** in a project, every quoted path in `static_extend/` pages and `.js` files that starts like a `config_api` route (`/admin`, `/my`, `/auth`, the project's own `/<feature>`, ...) must be a `config_api` route; `${...}` counts as one route value, anything after `?` or `#` is ignored, `/static/` files and third-party URLs are not checked. A route Atom renames or removes now fails the check after sync with the page, line and path, instead of failing in production. AGENTS.md (Front end) says how to fix it: change the page, never `config_api`.

## [16.3.1] - 2026-11-19

- **`config.py` sections:** the one `# integration` section is split by kind of service into `# database`, `# queue`, `# cloud` (aws, azure, msgraph, sftp), `# messaging`, `# ai` and `# monitoring`; `config_google_login_client_id` moves to `# auth`. Keys and defaults are unchanged; [docs/config.md](docs/config.md) splits its Integrations table the same way.

## [16.3.0] - 2026-11-18

- **`script.check` names step:** in a project, every `app_state.func_*` its code calls (`function_extend`, `router_extend`, `script_extend`, `files_extend`, `config_extend.py`) must be defined in Atom or the project; an unknown name fails the check with its file and line, so a function Atom renamed or removed fails in the check after sync instead of on that route in production.
- **pgweb filter:** `LIKE`/`ILIKE` without a `%` in the value now search for it anywhere (`adm` finds `admin`; before it matched only the whole value), and they are offered on every column type (numbers, dates, uuid, json, arrays, enums), compared as text.
- **AGENTS.md Update:** the speed audit also reads the evidence in `/admin/monitor` (each table's sequential vs index scans, the slowest queries) when the agent has database access.

## [16.2.0] - 2026-11-18

- **Index sort order:** a btree index column may name its order, `"btree(score desc nulls last,id)"`, so a list sorted `score desc nulls last, id` reads in index order instead of sorting the whole table; startup refuses an unknown order or one on another index type.
- **`config_column_private_read_blocked`:** per table, the columns `/private/*` reads (object-read, its export, groupby, distinct) may not select, filter, sort or group by. Atom blocks `script_run`'s `started_by`, `host`, `step`, `message` and `peak_memory_mb`, so any user may read the run list but not the server details. A project that read those through `/private/*` reads them through `/admin/*` instead.
- **readme:** an Update section: step 1 `python3 sync.py` (Atom's core), step 2 the prompt that brings the project's own code in line with `AGENTS.md`.

## [16.1.0] - 2026-11-18

Updating a project is two steps: `python3 sync.py` (Atom's files, exactly) and one prompt, `Update this repo to the latest Atom: follow Update in AGENTS.md`, which sync now prints at the end. `docs/align.md` moved into `AGENTS.md` as its **Update** section (sync removes the old file), so the rules and how to apply them are in one file. Nothing to change in projects.

## [16.0.1] - 2026-11-18

Account menu rule clarified in `AGENTS.md` and `docs/frontend.md`: the five items stay; new needs grow inside them (Sync is the whole sync flow, Settings takes new settings, My profile new profile fields), a sixth item only for a real account need; a page's actions and features, Users included, are header buttons left of the avatar. Nothing to change in projects.

## [16.0.0] - 2026-11-18

**Upgrade (projects must change):** `config_api` ids are renumbered 1, 2, 3, … in route order (a project's own routes stay at 200 and up). The permission routes are now `/permission/object-update` 59, `/permission/object-delete` 60, `/permission/user-create` 61, `/permission/user-update` 62, and the Postgres query runner write 86 (was 136, 137, 138, 139 and 6). In each project: change these ids in its pages and docs (for example a page's create and update permission constants), and in `users.permissions` replace the old ids with the new ones (back up first; root gets its `/admin` ids again at startup).

- **Rules for every project:** `AGENTS.md` is shorter and the source of truth, each rule marked Enforced, Rule or Default, with the project structure; the detail moves to `docs/backend.md` (structure, data, settings, routes, scripts, scale and speed, security) and `docs/frontend.md` (replaces `docs/page.md`: login, the 5-item account menu, sync, settings, screens, layout, size and colour, scale), with user management in its own `docs/user-management.md`. Atom is a backend: front-end parts are Defaults.
- **`docs/align.md`:** one procedure for an AI agent to bring a project, or a folder of them, up to the latest Atom and in line with `AGENTS.md`, auditing structure, security, speed and scale, pages and clean-up in one run.
- **`script.check` standard score:** in a project, the summary line ends with `standard Rules x/y, Defaults x/y` and lists what is missed (secrets in code, asyncpg only, `.env` ignored, feature files, page login flow, account menu, sync, settings, export, no outside scripts, viewport, CSS variables). Report only: it never fails the check.
- **Page theme default:** the theme block reads `<html data-default-theme>`; an app page starts light, Atom's own pages stay dark.
- **PgWeb:** a field modal of one size for every type, editing by type (JSON editor, array item rows, true/false, date and date-time pickers, `users.password` hashed); a compact Add row form with the columns set later folded; filters on the Columns, Indexes and Constraints tabs with a Reset; every download asks first and says what it holds; the row panel shows `table.key` with a copy icon and downloads the row vertically; the query runner reports a write's status, and Explain refuses a script.

## [15.8.0] - 2026-11-17

Monitor, Analytics and PgWeb get clearer, shorter and more consistent; Monitor gains a database upgrade check. Nothing to change in projects; set `config_postgres_storage_gb` to use the disk part of the check.

- **Monitor, Database tab: upgrade check.** One verdict (no upgrade needed, keep an eye on it, upgrade recommended) from the server's own counters: disk (how full, and when it fills, with the new optional `config_postgres_storage_gb`), connections, memory (reads served from RAM), work memory (spills to disk), write load (WAL per checkpoint interval against `max_wal_size`) and deadlocks; an upgrade lists what to ask DevOps for, with a button that copies the request. The connection picker is gone: the tab reads the master database, named once in the page header.
- **Monitor:** shorter texts on every tab; chart bars show their value on hover (a tip drawn by the page, not the browser's slow `title`).
- **Analytics:** each figure in one section only, with the range dropdown above the figures it changes and each one's change against the previous period; new charts (active users, response time, error rate) and an Overview of headlines that open their section; tiles with rows behind them open a list in a dialog, paged after a cursor (`/admin/object-read` for users, no total count); chart values on hover.
- **Monitor, Analytics and PgWeb:** the database under the page name as host / database (the host shortened where narrow, so the database shows); a click opens its URL, password hidden, with a copy icon.
- **PgWeb:** the query runner is the first row of the table list; dialogs restyled; copy buttons work where the browser blocks the clipboard API.
- **API page:** the refresh icon is gone from the search bar (Sync re-downloads the list).

## [15.7.1] - 2026-11-17

`readme.md` shows the version as a release badge (the latest GitHub Release, updated by CI) instead of a `Version` line, so a release no longer edits `readme.md`; a test still checks `ATOM_VERSION` and the top `CHANGELOG.md` entry agree. Nothing to change in projects.

## [15.7.0] - 2026-11-17

Standard versioning: release notes moved from `docs/sync.md` to `CHANGELOG.md` at the root (synced to projects); each version is a git tag `vX.Y.Z` and a GitHub Release, created by CI once the tests pass on the version's commit (every earlier version is tagged too). `python3 sync.py --ref v15.7.0` pins or rolls back a project by version (a commit id still works). Tests check `ATOM_VERSION`, `readme.md` and the top `CHANGELOG.md` entry agree. Nothing to change in projects.

## [15.6.1] - 2026-11-17

The fast route lookup uses only public FastAPI and Starlette APIs (no private `_IncludedRouter`, `_get_fastapi_scope`, `_FASTAPI_*`), so a FastAPI upgrade can't silently break it; it covers the same Atom routes. API page: the runner's cURL button sits in the request line before Copy, and the duplicate header download buttons (runner and cURL dialog) are gone; each cURL card keeps its own download. Nothing to change in projects.

## [15.6.0] - 2026-11-17

Limits even admins have: every `/admin/*` route that writes or grants access checks the role, deactivation and permission against the database on each call and is rate limited (60 a minute; user and object delete keep their own); `user_check_permission` gains a `realtime` mode. Audit columns (new `config_column_audit_blocked`) are refused in admin create, update and CSV import, and imported rows get the importing admin as `created_by_id`. `/admin/postgres-query-runner-write` takes one `INSERT`, `UPDATE` or `DELETE`, the last two with a `WHERE` (schema changes go through `config_postgres`, PgWeb for anything else). No user changes their own role, permissions or deactivation through the admin or permission routes. Nothing to change in projects, unless a project's own `config_api` overrides an `/admin/*` entry: give it the same checks.

## [15.5.0] - 2026-11-17

`/admin/user-create` and `/permission/user-create` also take other `users` columns (profile fields, a project's own columns such as a region) and create the user with them in one insert, so a user never exists half set up. Refused by name, nothing created: columns in `config_permission_user_column_blocked` and `config_column_users_blocked` (sign-up, login, verification, permissions, system), `id` and `deactivated_at`; values get the usual column rules and the password is hashed. Callers sending only role, username and password are unchanged. Nothing to change in projects.

## [15.4.1] - 2026-11-17

Atom's repository gets the files open-source contributors expect: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, issue and pull request templates in `.github/`, and `docker-compose.yml` for local Postgres (PostGIS), Redis and RabbitMQ. None of them is synced; `.gitignore` `# atom` now allows those three root names. Nothing to change in projects.

## [15.4.0] - 2026-11-16

A Claude client: with `config_anthropic_key` in `.env`, Atom opens `app_state.client_anthropic` (the official `anthropic` SDK, async) and closes it at shutdown; without the key nothing is imported. `func_anthropic_json` returns JSON that always matches a schema (example in [extend.md](extend.md)), and the AI SQL generators accept `ai: "claude"`. Sync without `--no-venv` once, to install `anthropic`. Nothing else to change in projects.

## [15.3.1] - 2026-11-16

[timescaledb.md](timescaledb.md) now opens with the main steps for a TimescaleDB database of its own (`config_postgres_url_<name>`, a normal Postgres URL, so the app gets its pool in `client_postgres_dict`; the schema in `files_extend/<feature>_schema.sql`, run in that database; then the feature's APIs and page) and a table of standard practices. Docs only; nothing to change in projects.

## [15.3.0] - 2026-11-16

The Admin page is now **Analytics** (`/page/analytics`; `/page/admin` is gone): read-only insights for developers, the same role 1 login, sections Overview, Users, Access, API traffic, Errors and Data, and each table's insights. Rows, SQL and exports are PgWeb's, and changes go through PgWeb or the API page. Also: the API page's Log in opens the login route's runner (any user, any role), PgWeb's SQL Runner sits at the top of its sidebar, every Atom page shows the Atom version after its title, and the monitor's server info names the master database (host / database). Nothing to change in projects; bookmarks to `/page/admin` must move to `/page/analytics`.

## [15.2.0] - 2026-11-16

Root (id 1) holds exactly the `/admin` permission routes: every startup sets its `permissions` to that list instead of only adding to it, so a stale id (a route that lost its permission check) or a `/permission` route granted to root by hand is removed at the next start. Grant `/permission` routes to other users. Nothing to change in projects.

## [15.0.0] - 2026-11-16

**Upgrade (projects must change):** The `/permission` route settings are together in one `# permission` section, all named `config_permission_*`: rename `config_table_permission_write_allowed` to `config_permission_table_write_allowed` and `config_column_users_permission_blocked` to `config_permission_user_column_blocked` in `config_extend.py` (startup names the new key if an old one is still set). `config_permission_user_roles` keeps its name.

## [14.3.0] - 2026-11-16

`PUT /permission/user-update` takes any `users` column except those in the new `config_column_users_permission_blocked` (`role`, `permissions`, `username`, `email`, `mobile`, ...; startup refuses a list without `role` and `permissions`), several at once, for an app's Edit profile; `password` still goes alone. Nothing to change in projects.

## [14.0.0] - 2026-11-16

**Upgrade (projects must change):** `config_permission_user_create_roles` is now `config_permission_user_roles` (startup names the new key if the old one is still set): rename it in `config_extend.py`. The same list now also limits the new `PUT /permission/user-update` (permission 139): `{id, name}`, `{id, password}` or `{id, deactivated_at}` (a timestamp blocks, `null` restores), only for users whose role is in the list. Nobody holds 139 by default. To make a block take effect at once instead of at the user's next token renewal, set `config_api_global_user_check_deactivated = "realtime"`.

## [13.2.0] - 2026-11-16

`POST /permission/user-create` (permission 138): `{username, password, role}`, for an app's own user management. Off twice by default: nobody holds 138, and `config_permission_user_create_roles` (now `config_permission_user_roles`) is `[]`; set the roles it may create in `config_extend.py` (from 2; startup refuses 1).

## [13.0.0] - 2026-11-15

**Upgrade (projects must change):** A new route group, `/permission/*` (`router/permission.py`, between private and admin): token plus a permission, any role. `/private/object-update` and `/private/object-delete` are now `/permission/object-update` and `/permission/object-delete` (same ids 136, 137, so granted users keep them), and `config_table_private_write_allowed` is `config_table_permission_write_allowed`: rename both in `config_extend.py` and in the page. Startup now refuses a `/permission/*` route without `user_check_permission`, and a route with a role, permission, deactivated or deleted check whose `is_token` is not `True`. Root gets every `/admin` permission route at startup, a project's too.

## [12.0.0] - 2026-11-15

**Upgrade (projects must change):** `/private/users-list` is now `/private/user-read` (same id 112, token only). It reads `users` like `/private/object-read`: `filter`, `order` (default `id desc`), `after`, `page` and `limit`, and no `role`; send `filter=["role = 2"]` instead. It returns the columns in `config_column_users_private_read` (`id`, `username`, `role`, `created_at`, `deactivated_at`) and refuses filters or order on any other `users` column. Rename the route wherever a project or client calls it.

## [11.0.0] - 2026-11-14

**Upgrade (projects must change):** The `users` columns `title` and `description` are now `job_title` and `about` (clearer on a user). Startup adds the new ones; Atom never drops a column, so the old two stay in the database: copy any values across and drop them yourself (`ALTER TABLE users DROP COLUMN title, DROP COLUMN description`), and rename `title` and `description` wherever a project reads or writes them on `users`. `email_secondary` and `mobile_secondary` are now checked by `config_column_regex` (an email; 6–20 digits with spaces, dashes and a leading +).

## [10.0.0] - 2026-11-14

**Upgrade (projects must change):** Per-user permissions are enforced: a route with `user_check_permission: {"mode": "token"}` admits only users whose `users.permissions` holds its `id` ([auth.md](auth-permission.md)). Atom's samples: `/admin/postgres-query-runner-write` (6) needs role 1 and permission 6; `/admin/user-delete` (132) needs permission 132 only. Root (id 1) gets both at startup; root logs in again to use them, and other admins need a grant through `/admin/user-update`.

A project that sets `config_column_int_mapping["users"]` keeps Atom's labels (startup refuses a permission route without one):

```python
"users": {**base_config_column_int_mapping["users"], "role": {1: "Admin", 2: "General"}},
```

## [9.0.0] - 2026-11-14

**Upgrade (projects must change):** `config_sql` and `config_table` are removed: the startup queries are Atom's own code now, and a table's buffer size is a plain setting. A project that set either (startup stops, naming the new keys) sets plain values instead, in `config_extend.py` or `.env`:

| Before | 9.0.0 |
|---|---|
| `config_sql["config"]` (its `limit`) | `config_cache_row_limit_config` |
| `config_sql["users_role"]`, `["users_deactivated"]`, `["users_deleted"]` | `config_cache_row_limit_users_role`, `_users_deactivated`, `_users_deleted` (`0` = off) |
| `config_sql["profile_metadata"]` | `config_profile_metadata_sql` |
| `config_table["<table>"]["buffer_limit"]` | `config_buffer_limit_<table>` (Atom sets `config_buffer_limit_log_api = 1000`) |

`config_extend.py` sections are now `# base`, `# atom`, `# extend` (was `# misc`): move plain overrides of Atom's settings into `# atom`, keep only the project's own settings under `# extend` ([extend.md](extend.md)). Layout only; nothing checks it.

A script's schedule is `config_schedule_script_<script>` (was `config_schedule_<script>`), so it never clashes with the scheduler's own `config_schedule_timezone` and `config_schedule_check_sec`. Rename each one in `config_extend.py`, `.env` and the server's settings (`config_schedule_postgres_cleanup` → `config_schedule_script_postgres_cleanup`); an old name, even `off`, stops startup naming the new one.

## [8.0.0] - 2026-11-12

**Upgrade (projects must change):** - Two of Atom's scripts were renamed: `script/cleanup.py` → `script/postgres_cleanup.py` and `script/schema_plan.py` → `script/postgres_schema_plan.py` (run them as `venv/bin/python -m script.postgres_cleanup` and `script.postgres_schema_plan`). The setting `config_schedule_cleanup` is now `config_schedule_postgres_cleanup`: a project that sets the old name renames it (an old name that is not `off` stops startup: no script named cleanup).
- Every script starts with `# type: job` (runs once and exits) or `# type: continuous` (runs until stopped). Add it as the first line of each `script_extend/` script, then a blank line; a scheduled script without `# type: job` stops startup, and a `continuous` one is never scheduled ([schedule.md](schedule.md)).

## [7.0.0] - 2026-11-11

**Upgrade (projects must change):** Three settings were renamed; a project that sets one in `config_extend.py` or `.env` renames it (the old name stops startup, naming the new one):

| Before | 7.0.0 |
|---|---|
| `config_otp_retention_day` | `config_retention_day_otp` |
| `config_log_api_retention_day` | `config_retention_day_log_api` |
| `config_users_delete_retention_day` | `config_retention_day_users_delete` |

OTP and API-log cleanup now run as `script/cleanup.py` on `config_schedule_cleanup` ([schedule.md](schedule.md)); a new table, `script_run`, is created at startup.
