# 🗄️ PostgreSQL, Query Engine, Buffering & Logging

Atom provides a comprehensive database layer powered by **asyncpg**, featuring connection pooling, read replicas, raw SQL query runners, in-memory write buffering, and dedicated audit logging.

---

## 1. Connection Pooling & Read Replicas

Atom manages asynchronous PostgreSQL connection pools initialized during startup in `main.py`.

### Databases by name (`client_postgres_dict`)
Every database is one `.env` line, `config_postgres_url_<name>`. `master` is required and is the default database (writes, users and auth, config, schema init; [master holds auth](#master-holds-auth-other-databases-hold-data)):
```bash
config_postgres_url_master=postgresql://atom:secret@localhost:5432/atom
config_postgres_url_replica1=postgresql://reader:secret@replica-host:5432/atom
config_postgres_url_analytics=postgresql://analyst:secret@analytics-host:5432/warehouse
config_postgres_pool_min_size=1
config_postgres_pool_max_size=10
config_postgres_pool_max_size_analytics=3    # optional, per database: analytics gets at most 3, the others 10
```
`config_postgres_pool_min_size_<name>` / `config_postgres_pool_max_size_<name>` size one database's pool; a database without them uses the shared two. The same works for SQL Server (`config_mssql_pool_min_size_<name>`, `config_mssql_pool_max_size_<name>`). A size for a name that has no URL (a typo such as `_tset`), or a max below its min, stops startup.
`config_postgres_query_timeout_sec` (default `0`, no limit) cancels any query on the app's pools that runs longer, so a hung query cannot hold a pool connection for good; it applies to startup's schema changes and exports too. If startup fails while opening the pools, the ones already open are closed.
Each name becomes a pool in `app.state.client_postgres_dict` (for example `client_postgres_dict["master"]`) with its schema in `app.state.cache_postgres_schema_dict`. Code that always uses the main database reads `client_postgres_dict["master"]`. Every URL needs a name: an unsuffixed `config_postgres_url` (also `config_redis_url`, `config_clickhouse_url`, `config_mssql_url`) or an empty `config_postgres_url_` stops startup.

### Master holds auth; other databases hold data
Atom's login users live in **`master` only**: `users`, tokens, permissions, API keys, OTP, two-factor and the user routes (`/auth/*`, `/my/user-*`, `/admin/user-*`) always read and write `master`. Every other database (`analytics`, `logs`, `telemetry`, a TimescaleDB, a warehouse) is for data: its own tables in its own `config_postgres_schema_<name>`, reached by the object and table routes with `?connection=<name>` and by project code through `client_postgres_dict["<name>"]`. A user always logs in through `master`, and the same token then works on any database the route allows.

A table named `users` in another database is a plain table: no login, no admin user, no login triggers.

Several separate projects don't share one Atom app and switch auth per database: each project is its own Atom app with its own `master`. To keep hosting cheap, the apps can share one App Service plan and one Postgres server (one database each), each on its own subdomain.

### Read replicas and other databases: closed until their schema opens them
Every table route (`/public`, `/private`, `/my`, `/admin` object and table-column routes, CSV import) checks the `control` of the database it runs on, and nothing else: there is no fallback to master. A database with only its `.env` line and no `config_postgres_schema_<name>` is closed to every table route, admin included (403 `database replica1 has no config_postgres_schema_replica1: add one whose control lists the tables to open`). The query runners, PgWeb and `/admin/postgres-schema` still work on it (by the route's permission id), and project code uses `client_postgres_dict["<name>"]` freely. Startup never changes a database without a schema.

A read replica of master lists what each group reads there, in a schema with `control` only (no `table`: Atom connects and gates, never alters it):
```python
# config_extend.py (config_postgres_url_replica1 in .env)
config_postgres_schema_replica1 = {"control": {"public_read": ["product"], "private_read": ["product", "report"], "admin_read": ["*"]}}
```

| Schema | What it opens |
|---|---|
| none | Nothing to the table routes (403); query runners, PgWeb and project code only |
| `{}` or `{"table": {}, "control": {}, "sql": {}}` | Nothing: a database with its own schema that opens no table |
| `control` only (a replica, a database made outside Atom) | The tables its access lists name; startup checks each one exists there. Such a table has no column rules (`read_blocked`, `write_blocked`, `ownership`): every column is visible to the groups it is opened to |
| `table` + `control` (+ `sql`) | Atom creates and migrates the tables of `table`; access, guards and numbers from `control` |

| On `?connection=replica1` | What happens |
|---|---|
| Reads (`object-read`, exports, group-by, distinct) | Read from the replica when its `control` lists the table for that group (`public_read`, `private_read`, `my_read`, `admin_read`) |
| Mark-as-read (`/my/object-read` with `received_by_id`) | Written to the database it read from: a read-only replica refuses it, so read messages from master |
| `/my/profile`, `/private/user-read` and every user route | Always master; they take no `connection` |
| A write route flagged for `connection` | Refused (403) unless the replica's `control` lists the table; give the replica a read-only login too |

#### Example: read an outside database (shop)

| Step | Set | Result |
|---|---|---|
| 1 | `.env`: `config_postgres_url_shop=postgresql://reader:<password>@<host>:5432/shop`, alone | Pool opened, tables read, startup never changes `shop`. Every table route on `?connection=shop` answers 403 `database shop has no config_postgres_schema_shop: add one whose control lists the tables to open`; query runners, PgWeb and `/admin/postgres-schema` work by permission id; project code uses `client_postgres_dict["shop"]` |
| 2 | `config_extend.py`: `config_postgres_schema_shop = {"control": {"public_read": ["product", "category"], "private_read": ["order"], "admin_read": ["*"]}}` | Startup checks those tables exist in `shop` (stops naming a missing one) and changes nothing. `GET /public/object-read?connection=shop&table=product` works (also group-by, distinct, export); `table=order` on `/public` is 403 `add "order" to control.public_read in config_postgres_schema_shop`; admins read any table there |

An outside table has no column rules, so every column is visible to the groups it is opened to: open only tables safe to show whole. A table without `id` is read with `order=`.

### Picking a database per request (`?connection=<name>`)
`connection` is the one query parameter that picks which PostgreSQL database a request uses. Its value is a `<name>` from a `config_postgres_url_<name>` line in `.env` (`master`, `replica1`, `analytics`, ...).

| Situation | What happens |
| :--- | :--- |
| `connection` left out | The request uses `master` (the default) |
| `connection=<name>` on a route flagged `"is_connection_param": True` in `config_api` | The middleware (`func_middleware_postgres_select`) sets `request.state.client_postgres` to that database's pool and `request.state.cache_postgres_schema` to its schema from `cache_postgres_schema_dict[<name>]`; the route reads, filters and checks columns against that database |
| `connection=<name>` where `<name>` has no `config_postgres_url_<name>` | 404 |
| `connection=...` on a route without the flag | 400 `connection not allowed on this route`; the route always uses master |

Routes Atom flags: the reads `/my/object-read`, `/my/object-read-export`, `/my/message-inbox`, `/my/message-thread`, `/private/object-read`, `/private/object-read-export`, `/private/table-column-groupby`, `/private/table-column-distinct`, `/public/object-read`, `/public/object-read-export`, `/public/table-column-groupby`, `/public/table-column-distinct`, `/admin/object-read`, `/admin/object-read-export`, `/admin/table-column-groupby`, `/admin/table-column-distinct`, `/admin/postgres-schema`, `/admin/postgres-info`, `/admin/postgres-slow-queries`, `/admin/postgres-slow-queries-reset`, `/admin/postgres-query-runner-read`, `/admin/postgres-query-runner-read-export`, `/admin/postgres-query-ai`, `/admin/postgres-import`, `/admin/postgres-query-runner-write` and `/admin/monitor` (its Database tab); the writes `/my/object-create`, `/my/object-update`, `/my/object-delete`, `/my/object-delete-all`, `/my/message-delete-thread`, `/public/object-create`, `/admin/object-create`, `/admin/object-update` and `/admin/object-delete`. **One rule:** every route that takes a `table` takes `?connection=` and checks that database's `control` lists; every other route is checked only by its login, role or permission id (the Postgres tools take `?connection=` too). The list in `config_api` is the source of truth; a project flags its own routes the same way.

**Writes on another database.** Every generic write route (`object-create`, `object-update`, `object-delete` and `object-delete-all` under `/my` and `/admin`, and `/public/object-create`) checks access in the chosen database's `control` (`/admin` writes in its `admin_create`, `admin_update`, `admin_delete`) and its columns (`created_by_id`, `updated_by_id`, the ownership column) against that database's schema, and writes there; buffered rows (`mode=buffer`) are flushed to that database and queued jobs (`broker=`) carry its name to the consumer. Atom flags all of them: a write reaches a database only when that database's schema lists the table in the group's write list (`public_create`, `my_create`, `admin_update`, ...).

Two controls decide where a write can go: the database's `control` write lists (closed unless listed), and what the database user in `config_postgres_url_<name>` may do. Give each URL only the rights it needs: a read-only user for replicas and reporting databases. `/admin/postgres-query-runner-write` writes to any database its URL may write to, for users granted its id (86). A write the database refuses (a read-only replica) is an error, never redirected to master. Mark-as-read goes to the database it read from; `last_active_at` always to master ([read replicas](#read-replicas-and-other-databases-closed-until-their-schema-opens-them)).

The user routes (`user-*`, `/my/profile`, `/private/user-read`: users live in master) and `/my/object-create-mongodb` take no `connection`. SQL Server and ClickHouse routes pick their server with a body field also named `connection` (see section 3).
```bash
curl "http://localhost:8000/public/object-read?table=product&connection=replica1"     # replica1
curl "http://localhost:8000/public/object-read?table=product"                         # master
curl -H "Authorization: Bearer $TOKEN" "http://localhost:8000/admin/postgres-schema?connection=analytics"
```

**The schema per database.** `cache_postgres_schema_dict` holds every database's tables and columns (type, nullable, default, primary key, unique, indexes), read with `func_postgres_schema_read` at startup and again by `GET /admin/sync`. `GET /admin/postgres-schema` returns that cache for the chosen database (master, or `?connection=<name>`) without querying the database, as `{table: {column: {...}}}` with `datatype`, `is_nullable` (`"YES"` or `"NO"`, as in `information_schema`), `column_default`, `is_primary`, `is_unique`, `is_index`, `index_names` and `relation_type` per column, so it shows exactly the columns Atom checks requests against. A column added by hand in SQL appears there, and in the CRUD routes, after `/admin/sync` or a restart.

---

## 2. Declarative Schema Management

Each database has its own schema: `config_postgres_schema_<name>` is applied at startup to the database of `config_postgres_url_<name>`, master first. `config_postgres_schema_master` holds Atom's tables; a project adds one for another database in `config_extend.py`, and that database gets exactly what its schema lists (nothing of Atom's, no `users`). `table` and `sql` are optional: a schema with `control` only gates tables made outside Atom without changing them. A schema naming a database without a URL stops startup, and so does an access list naming a table that is not in that database.

A schema is `{"table", "control", "sql"}`. Each table is `{"column": [...]}`; its column keys hold the column's rules (`read_blocked`, `write_blocked`, `ownership`, `regex`, `int_mapping`). `control` holds the database's rules: extensions, switches, which tables each route group may use (`public_read`, `private_read`, `my_create`, ..., `admin_read`; closed unless listed; `["*"]` in an admin list = every table of that database), `row_update_disabled`, `row_delete_disabled`, `row_delete_max`, `buffer_limit` and `retention_day`. The schema is the one place a table's structure, access and labels are set; the keys and who enforces each are in [config.md](config.md#parts).

When `config_is_postgres_schema_init = True`, Atom inspects and automatically migrates each database on startup:
- Creates the PostgreSQL extensions of its `control.extension`.
- Creates missing tables declared in its `table` part, with their primary key: `id`, several columns (`device`, `time`), or none.
- Adds missing columns and alters types if necessary.
- Installs unique constraints, checks and indexes from the column specs.
- Attaches Atom's triggers (`is_truncate_disabled`, `is_updated_at_set`, `is_protected_delete_disabled`, `row_update_disabled`, `row_delete_disabled`, `row_delete_max`) only to the tables that database's schema lists.
- Only in `master`: the users setup, by the flat settings `config_is_root_user` (seeds and guards `admin`, id 1, role 1), `config_is_users_password_log`, `config_is_users_delete_log` and `config_is_totp_clear` (the `users` triggers).
- Runs its `sql` part last (for example `create_hypertable`, [timescaledb.md](timescaledb.md)).

```python
# config_extend.py: a second database, telematics (config_postgres_url_telematics in .env)
config_postgres_schema_telematics = {
"table": {"reading": {"column": [{"name": "device", "datatype": "text", "is_primary_key": True}, {"name": "time", "datatype": "timestamptz", "is_primary_key": True}, {"name": "speed", "datatype": "real"}]}},
"control": {"extension": ["timescaledb"], "admin_read": ["*"], "admin_create": ["*"]},
"sql": {"reading_hypertable": "SELECT create_hypertable('reading', 'time', if_not_exists => TRUE)"},
}
```

**`id` is optional.** A table with `id` (an integer) gets every generic route; on a table without it, create (when it has `created_by_id`) and read work (read with an `order`, e.g. `order=time desc`; without one, 400 `table has no id: pass order (e.g. order=time desc)`), while update, delete and relation fetch answer 400 `table '<name>' has no id: ... needs one`, before any SQL.

It reads the current tables, columns, indexes, constraints and triggers once (a few catalog queries for all tables), then changes only what differs from that database's `config_postgres_schema_<name>`; an unchanged database takes about 14 queries, so a start against a remote database stays near one second. Tables, the root user and triggers change in one transaction: other sessions see the old schema or the new one, and a delete guard is never missing while an instance starts. A trigger is recreated only when its definition differs, so a guard removed or edited by hand is put back on the next start. Extensions run before that transaction (a missing privilege is skipped) and custom `sql` after it.

**Busy tables and big changes.** In that transaction each table lock is waited for at most `config_postgres_lock_timeout_sec` (10 s): when another session holds a table that long, startup stops with `schema init: a table stayed locked ... nothing was changed` instead of hanging the deploy, and the whole change rolls back. To see what the next start would change before deploying, run the plan with the new code against the target database:

```bash
venv/bin/python -m script.postgres_schema_plan
venv/bin/python -m script.postgres_schema_plan --db telematics    # one database only
```

It plans every database that has a schema and a URL. It reads the catalog on a read-only connection, changes nothing, and prints each change, flagging the ones that lock or rewrite a table (`ALTER COLUMN ... TYPE`, `SET NOT NULL`, `CREATE INDEX` without `CONCURRENTLY`, `DROP`) with the table's estimated rows. A flagged change on a big table is better run by hand when it is quiet; the next start then finds nothing to change. Statements that run on every start (trigger functions, the root user) are only counted.

`venv/bin/python -m script.postgres_schema_plan --apply` prints the same plan, then runs it exactly as startup does (one transaction, the same advisory lock and lock timeout). With `config_is_postgres_schema_init = False`, startup changes nothing and only compares: if a database differs from its `config_postgres_schema_<name>` it stops, listing the changes, so the app never runs against a schema its code does not expect. A production deploy then is: `postgres_schema_plan`, read it, `postgres_schema_plan --apply`, start the app.

### Adding a database, end to end

| Step | What to set |
|---|---|
| Connect | `.env`: `config_postgres_url_<name>=postgresql://...`; the user owns the database's `public` schema (Atom creates the tables). Optional: `config_postgres_pool_max_size_<name>` |
| Schema | `config_extend.py`: `config_postgres_schema_<name> = {"table": {...}, "control": {...}, "sql": {...}}`, the same `<name>`, written whole (no Atom base). Column keys as in master ([config.md](config.md#column-keys)). Without a schema the database is closed to every table route; tables made outside Atom need only `control` ([read replicas](#read-replicas-and-other-databases-closed-until-their-schema-opens-them)) |
| Extensions | `control.extension` of that schema (`["timescaledb", "postgis"]`). One the user may not create: an admin runs `CREATE EXTENSION` once; startup skips it with a warning |
| Login | Nothing: users, tokens and permissions stay on master; the same token works on every database |
| Admin routes | `/admin/object-*`, `/admin/table-column-*`, `/admin/postgres-import` with `?connection=<name>` need both the route's id in `master.users.permissions` (root has all of them) and the table in that schema's `admin_create`, `admin_read`, `admin_update` or `admin_delete`; `["*"]` there opens every table of the database (`"admin_read": ["*"]`) |
| Other routes | List the tables in that schema's `control`: `public_read`, `private_read`, `my_read`, ... (closed unless listed). Reads take `?connection=` already; `/my` and `/public` writes need `"is_connection_param": True` on their `config_api` entry. `/my` needs `created_by_id` (and `updated_by_id` for update); `/public/object-create` needs `created_by_id` |
| Columns the routes need | Every generic create (`/my`, `/public`, `/admin`) needs a `created_by_id` column, every update an `updated_by_id`; soft delete a `deleted_at`. A table without `id` is read with `order=`; its update, delete and relation fetch, and the create of a table without `created_by_id` (device points), are the feature's own routes or `func_postgres_create` |
| Buffered writes | `mode=buffer` on a create, or `func_postgres_create(mode="buffer", connection="<name>")` from code; `control.buffer_limit` per table; `config_postgres_buffer_flush_auto_sec_<name>` for its own interval ([buffering](#4-in-memory-write-buffering)) |
| Retention | `control.retention_day` (needs a `created_at` column; deleted hourly by `script/postgres_cleanup.py`), or for a hypertable a TimescaleDB policy in `sql` ([timescaledb.md](timescaledb.md)) |
| Guards | `control.is_truncate_disabled` is on by default; `row_update_disabled`, `row_delete_disabled`, `row_delete_max` as needed (`row_delete_max` never on a hypertable) |
| Check | `venv/bin/python -m script.postgres_schema_plan --db <name>` shows what the next start changes; `GET /admin/postgres-schema?connection=<name>` what Atom sees |

Master only, whatever the database: the users-delete worker and `script.postgres_backup`. `/admin/postgres-query-runner-write?connection=<name>` runs one `INSERT`, `UPDATE` or `DELETE` on any database (id 86). Example calls on `telematics`:

```bash
curl -H "Authorization: Bearer $ADMIN_TOKEN" "http://localhost:8000/admin/object-read?connection=telematics&table=gps_point&order=time%20desc&limit=50"
curl -G -H "Authorization: Bearer $ADMIN_TOKEN" "http://localhost:8000/admin/table-column-groupby" --data-urlencode "connection=telematics" --data-urlencode "table=gps_point" --data-urlencode 'col=["device_id"]'
```

---

## 3. Query Runner & AI SQL Engine (`/admin/postgres-query-runner-*`)

Administrators can execute raw SQL. Reads accept `?connection=<name>` to pick a database; writes always use master:
```bash
curl -X POST "http://localhost:8000/admin/postgres-query-runner-read?connection=replica1" -H "Authorization: Bearer <admin_token>" -H "Content-Type: application/json" -d '{"sql": "SELECT count(*) FROM users;"}'
```
MSSQL and ClickHouse have their own routes: `/admin/mssql-query-runner-*` and `/admin/clickhouse-query-runner-*`. They take body param `connection` (default `master`) to pick a server from `config_mssql_url_<name>` or `config_clickhouse_url_<name>`; an unknown name returns 404.

### Natural Language AI SQL Generation:
When an OpenAI, Gemini or Anthropic (Claude) key is configured, `POST /admin/postgres-query-ai` (`func_postgres_query_ai`) turns a question into one validated SELECT from the cached schema (`cache_postgres_schema`): body `question`, `ai` (`gemini`, `openai` or `claude`), `execute` (default `false`). Without `execute` it returns `{sql, message, warnings}` for review; with `execute: true` it also runs the SQL through the read runner above (read-only transaction, 30 s timeout, `config_query_runner_read_limit` rows) and adds `rows`. `?connection=replica1` runs it on a replica. `POST /admin/clickhouse-query-ai` is the same for ClickHouse (body `connection`, reads with `readonly=1`).

A read-only transaction blocks every data and schema change, but not every side effect a function can have (`pg_terminate_backend`, `dblink`, advisory locks). For a full guarantee, point the connection at a replica or a login with only `SELECT` grants.

---

## 4. In-Memory Write Buffering

Atom can buffer high-volume write requests in application memory and insert them in bulk batches. This drastically reduces database round-trips for non-urgent records.

### The Two Runtime Buffers:
Lifespan initializes two independent buffer dictionaries on `app.state`:
1. **`buffer_postgres_create`**: Holds records submitted via object-create APIs with `mode=buffer`, and by project code calling `func_postgres_create(mode="buffer")`.
2. **`buffer_postgres_log_api`**: Holds request audit records produced by the HTTP middleware, for the database whose schema has `log_api`.

Each buffered row keeps its database: the buffer key is `<connection>|<table>|<columns>|<on_conflict>`, and a flush writes each database's rows through that database's pool (`client_postgres_dict[<connection>]`). A database whose pool is missing, or whose insert fails, keeps its rows for the next flush (counted under `buffer_flush` on the Monitor page's App tab, which lists each buffer with its database); the other databases are still written.

### Writing to another database from project code
A route that takes rows from another system (a device webhook, a feed) calls `func_postgres_create` with that database's pool, schema and name:
```python
await app_state.func_postgres_create(client_postgres=app_state.client_postgres_dict["telemetry"], client_postgres_conn=None, client_password_hasher=None,
    cache_postgres_schema=app_state.cache_postgres_schema_dict["telemetry"], buffer_postgres=app_state.buffer_postgres_create,
    buffer_rows_max=app_state.config_buffer_rows_max, buffer_full_mode="reject", column_regex=app_state.func_column_regex(app_state=app_state, table="gps_point", connection="telemetry"),
    buffer_limit=app_state.func_buffer_limit(app_state=app_state, table="gps_point", connection="telemetry"), mode="buffer", table="gps_point", obj_list=points,
    connection="telemetry", on_conflict="nothing")
```
| Argument | Effect |
| :--- | :--- |
| `connection` | The database name the pool and schema belong to (default `master`); buffered rows are flushed there |
| `on_conflict="nothing"` | `ON CONFLICT DO NOTHING`: a row that hits a primary or unique key is skipped, so a sender's retry or an overlapping backfill never fails a batch |
| (automatic) | `RETURNING id` only when the table has an `id` column: a TimescaleDB hypertable keyed on device and time has none, and returns `"created"` |

### Flush Modes:
| Mode | Description |
| :--- | :--- |
| `now` | Validate and insert records immediately into PostgreSQL (default). |
| `buffer` | Validate records and append to memory buffer. Returns immediate ack. |
| `flush` | Internal mode: bulk-inserts all pending records with a multi-row `INSERT`. |

Rows are taken out of the buffer before each insert, so concurrent requests never insert the same rows twice or lose rows added meanwhile. A failed insert puts its rows back at the front for the next flush.

### Periodic Background Flush Loop:
Atom runs a periodic background task (`func_postgres_buffer_flush_periodic_task`) draining both buffers, each database every `config_postgres_buffer_flush_auto_sec_<name>` seconds when set, else every `config_postgres_buffer_flush_auto_sec` (default 60s): for example `config_postgres_buffer_flush_auto_sec_telemetry=2` writes device points every 2 seconds while master keeps its minute. A name without a `config_postgres_url_<name>` stops startup. Each flush acquires `runtime_lock_postgres_buffer_flush` to serialize flushes and ensure no lost writes. A buffer is also written when one key reaches its row limit (the table's `buffer_limit`, else 100), on `GET /admin/sync` and once more at shutdown.

Buffered rows live in the process's memory: rows not yet flushed are lost if the process crashes. Keep the interval short for data a sender won't send again, and fill gaps from the sender's history API with `on_conflict="nothing"`.

---

## 5. API Logging & Telemetry (`log_api`)

Atom writes one small row to the `log_api` table for every request to a `config_api` route (failed writes are counted on the Monitor page's App tab, `GET /admin/monitor?view=app`; rows wait in the buffer and are retried). Routes with `"is_log_api": False` and paths that are not routes (static files, `/favicon.ico`, 404s) are never logged. It is a lightweight request log: codes instead of text, no path; for full tracing use a service such as Sentry (`config_sentry_dsn`).

### Columns:
- `created_at`, `created_by_id` (the user, or null), `request_id` (sent back as `x-request-id`), `error`.
- `api_id` (smallint): the route's `config_api` id; `/info` names it (`int_mapping.<log database>.log_api.api_id`: id → path). One path, one method, so the id is the API.
- `method` (smallint: 1 GET, 2 POST, 3 PUT, 4 PATCH, 5 DELETE), `status_code` (smallint), `response_time_ms`, `response_type` (smallint: 1 direct, 2 cache set, 3 cache hit, 4 background, 5 error), `ip_address` (`inet`, empty when the caller has no IP address).
- `query_param`, `request_header`, `response_header`, `request_body`, `response_body`: filled only with `config_is_log_api_detail` (off by default; the query string with secret and opaque values masked; (text bodies only: JSON, XML, plain text, `multipart/mixed`; up to `config_log_api_detail_max_kb`; secret headers masked, bodies only with `config_is_log_api_detail_mask`; see [config.md](config.md)).

### Storing Logs in an Isolated Database:
To keep high-volume log writes from contending with business transactions, route API logs to a dedicated PostgreSQL database:
```bash
# .env
config_postgres_url_master=postgresql://atom:pass@primary-db:5432/atom
config_postgres_url_logs=postgresql://logger:pass@logs-db:5432/atom_logs
```
Then move the `log_api` table into that database's schema in `config_extend.py`: out of master's schema and every list of master's `control` (an access list naming a table missing from its database stops startup; a guard or number naming a table not in the schema's `table` part too), into the logs one with its control entries, admin lists included so the Monitor page reads it (the same definition, not a copy). The database whose schema has `log_api` gets the logs:
```python
config_postgres_schema_master = {
**base_config_postgres_schema_master,
"table": {k: v for k, v in base_config_postgres_schema_master["table"].items() if k != "log_api"},
"control": {k: [t for t in v if t != "log_api"] if k != "extension" and isinstance(v, list) else {t: n for t, n in v.items() if t != "log_api"} if isinstance(v, dict) else v for k, v in base_config_postgres_schema_master["control"].items()},
}
config_postgres_schema_logs = {
"table": {"log_api": base_config_postgres_schema_master["table"]["log_api"]},
"control": {"my_read": ["log_api"], "admin_read": ["*"], "row_update_disabled": ["log_api"], "buffer_limit": {"log_api": 1000}, "retention_day": {"log_api": 7}},
}
```
Startup stops while API logging is on and `log_api` is in no schema, or in two. `/admin/monitor?view=app` shows it as `log_database`. Atom resolves `app.state.client_postgres_log_api = app.state.client_postgres_dict["logs"]` and routes log writes, cleanup and `/my/api-usage` to it.
