# Admin

Atom's built-in pages and its `/admin/*` routes: what each is, how to turn it on, and its guards. The page code rules are in [frontend.md](frontend.md).

## Pages

Pages live in `static/` (Atom's) and `static_extend/` (the project's): a top-level `<name>.html`, or a folder with `index.html`, is served at `GET /page/<name>` (public, revalidated each load); other files are served at `/static/...`. Two pages with one name stop startup. `/` serves `config_root_html_path` (the home page).

| Page | What it is | Login |
|---|---|---|
| Home (`/`) | Every page, from `GET /static-pages` (`{name, url, folder, path}` each); `config_is_home_atom_listed = False` lists only the project's | none |
| Atom (`/page/atom`) | A one-screen page about Atom, its chapters and story; no server calls | none |
| API (`/page/api`) | Every route from `/openapi.json`, a request runner (HTTP and WebSocket), cURL import and export, tree, raw and table views of a response | optional: any `/auth/login-*` run in the page logs it in |
| PgWeb (`/page/pgweb`) | A Postgres browser for a developer machine: tables, views, rows (cursor paging, filters, edit, add, delete by primary key), SQL runner with history, streamed downloads (CSV, SQL COPY, SQL INSERTs, JSON Lines, optional gzip), Database info and Database health (the database in the URL), Database server (the server it is on: key metrics, the login's permissions, settings, every database, queries, roles) | its own connection URL, [guards below](#pgweb) |
| Monitor (`/page/monitor`) | The app and its database, one tab per topic, from `GET /admin/monitor` | role 1 |
| Message (`/page/message`) | Direct messages between users ([messaging.md](messaging.md)) | token |

Pages that log in share the header's Sync and My profile (account and profile fields of `users`, each section edited on its own) and keep one localStorage key per page.

### PgWeb

PgWeb can run any SQL on any database it connects to, so `/pgweb` is off unless `config_is_pgweb_enabled = True`, for a developer machine only. Even then a request is accepted only when:
- it comes from this machine (`127.0.0.1`/`::1`) with no proxy or tunnel headers (`X-Forwarded-For`, ...);
- its `Host` is `localhost`, `127.0.0.1` or `[::1]` (any port), against DNS rebinding: open it as `http://localhost:<port>/page/pgweb`;
- its `Origin`, if any, is Atom's own address;
- it is `Content-Type: application/json` (no cross-site send without a CORS preflight).

Read-only mode runs on a pool whose transactions are all read-only, and refuses a script that holds transaction control anywhere (`BEGIN`, `START TRANSACTION`, `COMMIT`, `END`, `ROLLBACK`, `ABORT`, `SAVEPOINT`, `RELEASE`, `PREPARE TRANSACTION`, `SET TRANSACTION`, `SET SESSION CHARACTERISTICS`, `DO`, `CALL`, or any mention of `transaction_read_only`), comments and string literals aside. A write without `WHERE` asks for confirmation. Edits and deletes find the row by its single-column primary key and are refused when the row changed since it was shown; `users.password` is saved as an argon2 hash. Integers beyond ±(2^53−1) are sent as strings. Results show at most 10,000 rows or 16 MB; Download streams every row. Saved connections keep the password only while "Remember password" is ticked. PgWeb requests are not written to `log_api`.

### Monitor

| Tab | Shows |
|---|---|
| Users | Counts (active, deactivated, deleted, new, active in 24 h), users created over time, roles, API permissions with their holders |
| Log API | From the log database, last 24 hours: requests, error rate, response times, busiest and slowest APIs, status codes, active users, failing APIs and the latest 50 errors |
| Database | Upgrade signals (data size, connections, memory, work memory, write load, deadlocks, locks) with a request to copy for DevOps, long queries, biggest tables, most expensive statements |
| Memory | The answering worker: RAM (and 24 h history), objects, `app_state` by kind (sizes, never values), allocation tracing for 5 minutes |
| App | Versions, workers, routes, periodic tasks, background error counters, clients, write buffers, Redis queue jobs, each Redis server, every `config_*` (secrets and URLs only as set or not) |

With several workers, Memory and App describe whichever worker answers.

## Health

| Route | Answers |
|---|---|
| `GET /health` | `200` whenever the process runs |
| `GET /health-ready` | `200` only when every configured Postgres, Redis, MSSQL and ClickHouse pool answers a trivial query within 2 s (checked at once), else `503 not ready: <kind>.<name> did not answer`; names pools only, cached 5 s, not logged. Use it for a load balancer or App Service health check |

## Admin APIs

Each `/admin/*` route is open only to users whose `users.permissions` (in master) hold its `config_api` id; root (id 1) gets every admin id at each start, others only what `/admin/user-update` grants ([auth-permission.md](auth-permission.md)). The object, table-column and import routes also need the table in the `control.tier.admin` list of the database they run on ([database.md](database.md#read-replicas-and-other-databases-closed-until-their-schema-opens-them)); the other routes check the id only.

| Id | Route | Does |
|---|---|---|
| 63 | `POST /admin/cache-sync` | Flushes the create buffer, re-reads every schema cache, the OpenAPI spec, `cache_config` and the user role/status caches |
| 64 | `GET /admin/monitor` | The Monitor page's data, [below](#monitor-route) |
| 65–68, 72 | `/admin/object-create`, `-update`, `-read`, `-read-export`, `-delete` | Any row of the opened tables ([crud.md](crud.md#admin-object-routes)) |
| 69–71 | `/admin/user-create`, `-update`, `-delete` | Users ([auth.md](auth.md)) |
| 73, 74 | `GET /admin/table-column-groupby`, `-distinct` | [crud.md](crud.md#group-by-and-distinct) |
| 75 | `POST /admin/postgres-import` | CSV into a table, one transaction: form `mode` (`create`, `update`, `delete`; the last two need `id`), `table`, `file`, `?connection=`; audit and admin `write_blocked` columns refused; `created_by_id` / `updated_by_id` set when the table has them; `users.password` hashed |
| 76 | `POST /admin/mongodb-import` | A CSV into a MongoDB collection: form `mode` (`create`, `update`, `delete`), `database`, `table`, `file` |
| 77–81 | `/admin/blob-*` | Blob containers and files ([storage.md](storage.md)) |
| 82 | `GET /admin/postgres-info-read` | Server and database facts |
| 83 | `GET /admin/postgres-schema-read` | The schema cache, no query ([database.md](database.md#picking-a-database-per-request-connectionname)) |
| 84, 85 | `GET /admin/postgres-slow-queries-read`, `POST /admin/postgres-slow-queries-reset` | [Below](#slow-queries) |
| 86–89 | `/admin/postgres-query-runner-write` (ships off and stays off), `-read`, `-read-export`, `/admin/postgres-query-ai` | [database.md](database.md#query-runners-and-query-ai) |
| 90–96 | `/admin/mssql-query-runner-*`, `/admin/clickhouse-query-runner-*`, `/admin/clickhouse-query-ai` | The same for SQL Server and ClickHouse (body `connection`) |
| 101 | `POST /admin/webhook-create` | [webhook.md](webhook.md) |

### Monitor route

`GET /admin/monitor` (kept out of `log_api`; code in `function/monitor.py` and `function/memory.py`):
- `view`: `users` (default), `log_api`, `database`, `memory` or `app`;
- `group`: `day` (default, 7 days), `week` (12) or `month` (24), for users created;
- `connection`: the database for `view=database` (default `master`);
- `trace`: `start` or `stop` allocation tracing (5 minutes), with `view=memory`.

Background error counters on the App tab (per process, reset on restart): `log_api_write` (printed on the 1st and every 100th failure), `buffer_flush` (rows stay and are retried), `buffer_dropped` (log rows dropped at `config_buffer_rows_max`), `background_task` (`?is_background` requests), `cleanup`, `schedule` (a script's own failure is its `script_run` row, [schedule.md](schedule.md)), `mark_read`, `webhook_deliver`.

### Slow queries

`GET /admin/postgres-slow-queries-read` lists the database's most expensive statements from `pg_stat_statements` (master, or `?connection=`): `limit` 1–100 (20), `order` `total_time` (default), `mean_time` or `calls`. Each row: `calls`, `total_ms`, `mean_ms`, `max_ms`, `rows`, `shared_blks_hit`/`shared_blks_read`, `query` (values as `$1`), `share_pct`; `since` is the last reset. Without the extension: `{"is_enabled": false, "help": ...}`. `POST /admin/postgres-slow-queries-reset` clears this database's counters, to measure a fresh period.
