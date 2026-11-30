# Database

PostgreSQL through asyncpg: one pool per named database, picking one per request, schema sync at startup, the query runners, buffered writes and the `log_api` request log.

## Databases by name

Every database is one `.env` line, `config_postgres_url_<name>`. `master` is required and is the default ([master holds auth](#master-holds-auth-other-databases-hold-data)):
```bash
config_postgres_url_master=postgresql://atom:secret@localhost:5432/atom
config_postgres_url_replica1=postgresql://reader:secret@replica-host:5432/atom
config_postgres_url_analytics=postgresql://analyst:secret@analytics-host:5432/warehouse
config_postgres_pool_min_size=1
config_postgres_pool_max_size=10
config_postgres_pool_max_size_analytics=3    # optional, per database
```
- Each name becomes a pool in `app.state.client_postgres_dict[<name>]`, with its schema in `app.state.cache_postgres_schema_dict[<name>]`.
- `config_postgres_pool_min_size_<name>` / `config_postgres_pool_max_size_<name>` size one pool; the others use the shared two. The same works for SQL Server (`config_mssql_pool_min_size_<name>`, `config_mssql_pool_max_size_<name>`). A size for a name without a URL, or a max below its min, stops startup.
- Every URL needs a name: an unsuffixed URL setting (Postgres, Redis, ClickHouse, MSSQL) or an empty name stops startup.
- `config_postgres_query_timeout_sec` (default `0`, no limit) cancels any query on the app's pools that runs longer, startup's schema changes and exports included. If startup fails while opening pools, the open ones are closed.

### Master holds auth; other databases hold data

`users`, tokens, permissions, API keys, OTP, two-factor and the user routes (`/auth/*`, `/my/user-*`, `/admin/user-*`, `/my/profile`, `/private/user-read`) always use `master`. Every other database holds data: its own tables in its own `config_postgres_schema_<name>`, reached by the table routes with `?connection=<name>` and by project code through `client_postgres_dict["<name>"]`. The token from master works on every database the route allows. A table named `users` in another database is a plain table.

Separate projects do not share one Atom app: each is its own app with its own `master` (they can share one App Service plan and one Postgres server, one database each).

### Read replicas and other databases: closed until their schema opens them

Every table route (object and table-column routes of all tiers, CSV import) checks the `control` of the database it runs on, with no fallback to master. A database with a URL but no `config_postgres_schema_<name>` is closed to every table route, admin included: 403 `database replica1 has no config_postgres_schema_replica1: add one whose control lists the tables to open`. The query runners, PgWeb and `/admin/postgres-schema-read` still work on it (by permission id). Startup never changes a database without a schema.

A replica, or a database made outside Atom, gets a schema with `control` only (Atom connects and gates, never alters it); startup checks every listed table exists there and stops naming a missing one:
```python
# config_extend.py (config_postgres_url_replica1 in .env)
config_postgres_schema_replica1 = {"control": {"tier": {"public": {"read": ["product"]}, "private": {"read": ["product", "report"]}, "admin": {"read": ["*"]}}}}
```

| Schema | What it opens |
|---|---|
| none | Nothing to the table routes (403); query runners, PgWeb and project code only |
| `{}` | Nothing |
| `control` only | The tables its lists name. They have no column rules (`read_blocked`, `write_blocked`, `ownership`): every column is visible to the tiers they are opened to, so open only tables safe to show whole |
| `table` + `control` (+ `sql`) | Atom creates and migrates the tables of `table` |

On such a database: reads work when `control` lists the table for that tier; a write needs the table in the tier's write list and a database login that may write (a read-only replica refuses it, an error, never redirected to master); mark-as-read is written to the database it read from, so read messages from master. A table without `id` is read with `order=`.

### Picking a database per request (`?connection=<name>`)

| Request | Result |
|---|---|
| no `connection` | `master` |
| `connection=<name>` on a route with `"is_connection_param": True` | `func_middleware_postgres_select` sets `request.state.client_postgres` and `request.state.cache_postgres_schema` to that database's; the route checks tables and columns against it |
| `<name>` without a `config_postgres_url_<name>` | 404 |
| `connection` on a route without the flag | 400 `connection not allowed on this route` |

One rule: every route that takes a `table` (reads and writes, all four tiers) is flagged and checks that database's `control`; the Postgres tools (schema, info, slow queries, query runners, query AI, import, Monitor's Database tab) take it too and are checked by permission id. `config_api` is the source of truth; a project flags its own routes the same way. User routes and `/my/mongodb-object-create` take no `connection`. SQL Server and ClickHouse routes pick their server with a body field also named `connection`.

Writes on another database check its `control` write lists (`tier.admin.create`, `tier.my.update`, ...) and its columns (`created_by_id`, `updated_by_id`, the ownership column); buffered rows are flushed there and queued jobs carry its name. Give each URL only the rights it needs.
```bash
curl "http://localhost:8000/public/object-read?table=product&connection=replica1"
curl -H "Authorization: Bearer $TOKEN" "http://localhost:8000/admin/postgres-schema-read?connection=analytics"
```

`cache_postgres_schema_dict` holds every database's tables and columns, read by `func_postgres_schema_read` at startup and by `POST /admin/cache-sync`. `GET /admin/postgres-schema-read` returns that cache (no query) as `{table: {column: {datatype, is_nullable, column_default, is_primary, is_unique, is_index, index_names, relation_type}}}`. A column added by hand in SQL appears after `/admin/cache-sync` or a restart.

## Schema sync

`config_postgres_schema_<name>` is applied at startup to that database, master first. `config_postgres_schema_master` holds Atom's tables; a project adds one per other database in `config_extend.py`, written whole (nothing of Atom's, no `users`). A schema is `{"table", "control", "sql"}`; the keys and who enforces each are in [config.md](config.md#parts). A schema naming a database without a URL stops startup.

With `config_is_postgres_schema_init = True` startup:
- creates the extensions in `control.global.extension` (before the transaction; one the user may not create is skipped with a warning, an admin runs `CREATE EXTENSION` once);
- creates missing tables with their primary key (`id`, several columns, or none) and adds missing columns;
- changes a column's type (`USING col::type`, modifiers compared), `NOT NULL` and default to match, and rebuilds a `generated` column whose expression changed;
- creates the unique constraints, checks, indexes and Atom's triggers the schema lists, and removes the ones it made that the schema no longer lists;
- in `master` only: the users setup (`config_is_root_user`, `config_is_users_password_log`, `config_is_users_delete_log`, `config_is_totp_clear`);
- runs the `sql` part last (for example `create_hypertable`, [timescaledb.md](timescaledb.md)).

It never drops a table or a plain column, and never touches a table that is not in the schema; rename a column with its `old_name` key. It reads the catalog once and changes only what differs (about 14 queries for an unchanged database). Tables, the root user and triggers change in one transaction; a trigger is recreated only when its definition differs, so a guard removed by hand comes back on the next start. Each table lock is waited for at most `config_postgres_lock_timeout_sec` (10 s): past it startup stops with `schema init: a table stayed locked ... nothing was changed`.

```python
# config_extend.py: a second database, telematics
config_postgres_schema_telematics = {
"table": {"reading": {"column": [{"name": "device", "datatype": "text", "is_primary_key": True}, {"name": "time", "datatype": "timestamptz", "is_primary_key": True}, {"name": "speed", "datatype": "real"}]}},
"control": {"global": {"extension": ["timescaledb"]}, "tier": {"admin": {"create": ["*"], "read": ["*"]}}},
"sql": {"reading_hypertable": "SELECT create_hypertable('reading', 'time', if_not_exists => TRUE)"},
}
```

`id` is optional: without it create (when the table has `created_by_id`) and read (with `order=`, else 400 `table has no id: pass order (e.g. order=time desc)`) work; update, delete and relation fetch answer 400 before any SQL.

### Planning a change

```bash
venv/bin/python -m script.postgres_schema_plan                  # every database with a schema and a URL
venv/bin/python -m script.postgres_schema_plan --db telematics  # one database
venv/bin/python -m script.postgres_schema_plan --apply          # run the plan as startup would
```
The plan reads the catalog read-only, changes nothing, and flags changes that lock or rewrite a table (`ALTER COLUMN ... TYPE`, `SET NOT NULL`, `CREATE INDEX` without `CONCURRENTLY`, `DROP`) with its estimated rows. With `config_is_postgres_schema_init = False` startup only compares and stops when a database differs, listing the changes; a production deploy is then plan, read, `--apply`, start.

### Adding a database, end to end

| Step | What to set |
|---|---|
| Connect | `.env`: `config_postgres_url_<name>`; its user owns the database's `public` schema. Optional `config_postgres_pool_max_size_<name>` |
| Schema | `config_extend.py`: `config_postgres_schema_<name>`, column keys as in master ([config.md](config.md#column-keys)) |
| Login | Nothing: users stay on master |
| Admin routes | The route's id in `users.permissions` and the table in `control.tier.admin` (`["*"]` = every table) |
| Other routes | The tables in `control.tier.<tier>.<action>`; `/my` writes need `created_by_id` (and `updated_by_id` for update), `/public/object-create` `created_by_id` |
| Buffered writes | `mode=buffer`, `control.table.buffer_limit`, `config_postgres_buffer_flush_auto_sec_<name>` ([buffered writes](#buffered-writes)) |
| Retention | `control.table.retention_day` (needs `created_at`), or a TimescaleDB policy in `sql` |
| Guards | `control.global.is_truncate_disabled` (on by default), `row.update_disabled`, `row.delete_disabled`, `row.delete_max` (never on a hypertable) |
| Check | `script.postgres_schema_plan --db <name>`; `GET /admin/postgres-schema-read?connection=<name>` |

The users-delete worker and `script.postgres_backup` always use master.

## Query runners and query AI

`POST /admin/postgres-query-runner-read` runs one read in a read-only transaction (30 s timeout, `config_query_runner_rows_max` rows); `-read-export` streams it as CSV. `POST /admin/postgres-query-runner-write` (id 86) runs one `INSERT`, `UPDATE` or `DELETE`; it ships with `is_active: False` and stays off (never re-enabled: AGENTS.md): write through PgWeb on localhost, psql or a script instead. Both take `?connection=<name>`.
```bash
curl -X POST "http://localhost:8000/admin/postgres-query-runner-read?connection=replica1" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"sql": "SELECT count(*) FROM users"}'
```
`/admin/mssql-query-runner-*` and `/admin/clickhouse-query-runner-*` pick their server with body `connection` (default `master`, unknown name 404).

`POST /admin/postgres-query-ai` turns a question into one validated SELECT from the cached schema: body `question`, `ai` (`gemini`, `openai` or `anthropic`; anything else 400), `execute` (default `false`). Without `execute` it returns `{sql, message, warnings}`; with it, it also runs the SQL through the read runner and adds `rows`. Models come from `config_ai_model_gemini`, `config_ai_model_openai`, `config_ai_model_anthropic`. `POST /admin/clickhouse-query-ai` is the same for ClickHouse (`readonly=1`).

A read-only transaction blocks data and schema changes, not every side effect (`pg_terminate_backend`, `dblink`, advisory locks): for a full guarantee use a replica or a login with only `SELECT`.

## Read-only mode

`config_is_read_only = True` (with a read-only login as `config_postgres_url_master`, since startup builds its caches from master):
- every pool runs with `default_transaction_read_only=on`, so any write a route still attempts is refused by Postgres;
- schema sync, the buffer flush task, `log_api` rows and the shutdown flushes are skipped.

It does not stop writes to Redis, MongoDB, blob storage, queues, files, or Postgres connections opened by scripts and workers: do not run write consumers or the users-delete worker in a read-only deployment. Use a real read-only role as well.

## Buffered writes

`mode=buffer` on a create route, or `func_postgres_create(mode="buffer", ...)` from code, validates the rows and keeps them in memory (`app.state.buffer_postgres_create`; `buffer_postgres_log_api` holds the request log) to insert them in bulk later. The buffer key is `<connection>|<table>|<columns>|<on_conflict>`, and each database's rows are written through its own pool.

| Trigger | When |
|---|---|
| Interval | `func_background_buffer_flush_periodic_task`, every `config_postgres_buffer_flush_auto_sec_<name>` seconds for that database, else `config_postgres_buffer_flush_auto_sec` (60); a name without a URL stops startup |
| Size | A key reaching its table's `control.table.buffer_limit` (else 100) |
| Explicit | `POST /admin/cache-sync`, and once at shutdown |

- `config_buffer_rows_max` caps the rows pending in memory: past it a create gets 503 (`buffer_full_mode="reject"`); the request log drops its oldest rows instead.
- Rows are taken out of the buffer before each insert, so no row is inserted twice; a failed insert puts its rows back at the front, and a database whose pool is missing keeps its rows. Failures are counted under `buffer_flush` on Monitor's App tab.
- Each worker process holds and flushes its own buffer (several workers or instances share nothing until the rows are written).
- Unflushed rows are lost if the process crashes: keep the interval short for data a sender won't resend, and backfill with `on_conflict="nothing"`.

From project code, writing rows from another system into another database:
```python
await app_state.func_postgres_create(client_postgres=app_state.client_postgres_dict["telemetry"], client_postgres_conn=None, client_password_hasher=None,
    cache_postgres_schema=app_state.cache_postgres_schema_dict["telemetry"], buffer_postgres=app_state.buffer_postgres_create,
    buffer_rows_max=app_state.config_buffer_rows_max, buffer_full_mode="reject", column_regex=app_state.func_postgres_column_regex_read(app_state=app_state, table="gps_point", connection="telemetry"),
    buffer_limit=app_state.func_postgres_buffer_limit_read(app_state=app_state, table="gps_point", connection="telemetry"), mode="buffer", table="gps_point", obj_list=points,
    connection="telemetry", on_conflict="nothing")
```
`on_conflict="nothing"` skips rows that hit a primary or unique key; a table without `id` returns `"created"` instead of ids. Rows of one call must have the same keys ("object keys mismatch").

## Request log (log_api)

One small row per request to a `config_api` route, written through the buffer. Routes with `"is_log_api": False` and non-routes (static files, 404s) are not logged. Failed writes are counted on Monitor's App tab and retried. For full tracing use Sentry (`config_sentry_dsn`).

| Column | Holds |
|---|---|
| `created_at`, `created_by_id`, `request_id`, `error` | Time, user (or null), the `x-request-id` sent back, the real message of an error |
| `api_id` | The route's `config_api` id (`/info` maps id → key, `"GET /info"`) |
| `method`, `status_code`, `response_time_ms` | method 1 GET, 2 POST, 3 PUT, 4 PATCH, 5 DELETE |
| `response_type` | 1 direct, 2 cache set, 3 cache hit, 4 background, 5 error |
| `ip_address` | `inet`, empty without one |
| `query_param`, `request_header`, `response_header`, `request_body`, `response_body` | Only with `config_is_log_api_detail` (off): secrets and opaque values masked, text bodies up to `config_log_api_detail_max_kb`, bodies masked with `config_is_log_api_detail_mask` |

Tracing a failed request: every response carries `x-request-id` (a proxy's own is kept when it is a plain 8-64 character token); the same id is in `log_api.request_id`, the printed error line and Sentry's `request_id` tag. `SELECT * FROM log_api WHERE request_id = '<id>' AND created_at > now() - interval '1 day'` finds it (the `created_at` index keeps it fast).

`GET /my/api-usage-read?days=30` returns the caller's request count per API (`api_id`, `api`) from `log_api`. Newest calls show only after a flush; it is not a billing meter.

### A separate log database

```bash
config_postgres_url_logs=postgresql://logger:pass@logs-db:5432/atom_logs
config_postgres_db_log_api=logs
```
`config_postgres_db_log_api` (default `master`) names the database. At startup Atom moves `log_api` and its control entries from master's schema into that database's (creating `config_postgres_schema_logs` if missing) and creates the table there. Writes, flush, cleanup, Monitor's Log API tab and `/my/api-usage-read` use it. Leave `log_api` in `config_postgres_schema_master`; startup stops when the name has no URL or `log_api` ends up in two schemas.
