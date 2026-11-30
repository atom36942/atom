# Performance

How to measure Atom and what it already does to be fast. Measure first, change one thing, measure again: most request time is spent waiting on Postgres and Redis, so the database is usually the limit before Python is. Measured numbers for evaluators are in [benchmark.md](benchmark.md); the coding rules that keep Atom fast are in [backend.md](backend.md).

## Measure

**Load test.** `script/load_test.py` runs concurrent virtual users against a running server, one route at a time, and prints req/s, p50/p95/p99 and errors (run it with the `# command` line at the top of the file).

| Option | Use |
|---|---|
| `--url` | Server (default `http://localhost:8000`) |
| `--concurrency` | Users per route (50) |
| `--duration` | Seconds per route (20) |
| `--route` | Only this route; repeat for several |
| `--write` | Include routes that create rows (`my-create` inserts into `test`) |
| `--allow-remote` | Allow a non-localhost URL: a test server only, never production |

Routes: `info` (cached), `public-read-cached`, `private-read-db` (uncached, real database cost), `my-read`, `my-create`; `my-*` and `private-*` need a test user's token in `ATOM_LOAD_TOKEN`. Login routes are left out (their rate limits). The client competes with the server for CPU, so compare runs on the same setup only; any errors make the numbers untrustworthy; every request adds a `log_api` row.

**Queries per request (CI).** An integration test counts the exact Postgres queries of the busiest routes (login, token refresh, profile, object create, read, update, `/info`), background work included. A change that adds one fails CI; if intended, update `BUDGET` in that test in the same commit.

**Profile.** [py-spy](https://github.com/benfred/py-spy) (not in requirements): `py-spy record -o profile.svg --pid <pid> --duration 30` during a load test (`sudo` on macOS). Time inside asyncpg or redis is waiting on the database.

**Slow queries.** With `pg_stat_statements` in `shared_preload_libraries`, `GET /admin/postgres-slow-queries-read` lists the slowest queries and `POST /admin/postgres-slow-queries-reset` clears them ([admin.md](admin.md#admin-apis)); then `EXPLAIN ANALYZE` the high total-time ones.

## Settings

| Setting | Effect |
|---|---|
| `config_uvicorn_workers` | Server processes started by `python main.py` (start near the CPU count). With more than one, every `inmemory` cache, rate limit and user check in `config_api` must use `redis` (user checks may use `realtime` or `token`); startup refuses otherwise. Start `python main.py`, not `uvicorn --workers`, which skips these checks |
| `config_postgres_pool_max_size` (`_<name>`) | Each worker opens its own pools; startup warns when workers × pool sizes can exceed the server's `max_connections` |
| `config_token_cache_max` (10,000) | Verified tokens kept per worker until their `exp` (about 9 MB full): 0.2 µs instead of 18–34 µs per request, `/info` +27%. `0` verifies every request (debugging auth, token revocation) |
| `config_is_fastapi_telemetry` (`False`) | Skips FastAPI's per-request OpenTelemetry check (about 1%); `True` only with a provider |
| `config_is_uvicorn_access_log` (`False`) | No console line per request (`log_api` has them): `/info` +31%. With `uvicorn main:app` add `--no-access-log` |
| `config_sentry_traces_sample_rate` (0.05) | Share of requests traced; every error is still sent |
| `config_request_body_max_kb` (10 MB), `config_request_form_max_kb` (100 MB) | Bodies over them get 413 before being read: a 300 MB body is refused in 0.3 s instead of taking 1.4 GB |
| `config_api_cache_inmemory_max_kb` (100 MB) | The in-memory response cache drops its oldest entries past it |

Every table read by owner needs `"index": ["btree(created_by_id,id)"]` (or the ownership column's): on 100,000 rows a user's read went from 14 ms to 0.03 ms, `/my/object-read` 3.2× req/s. Indexes are declared in the schema; startup drops `idx_*` indexes it does not know, and building one on a large table blocks its writes.

## What Atom does

| Technique | Where | Gain (measured) |
|---|---|---|
| Plain ASGI middleware, not `@app.middleware("http")`: routes run inline, only cached routes copy their body | `main.py` | +33% req/s, `/info` p99 77 → 11 ms |
| (method, path) → route table, then the route called directly when it has no dependencies | `func_app_route_lookup_add` | 0.56 µs per route position → 0.03 µs; +5–18% |
| orjson responses, dates written by orjson | `func_app_response_json` | 20 rows 42 → 16 µs |
| `app.state` values as plain attributes | `func_app_fastapi_create` | 2.5–4.4 µs per request |
| Param converters, filter patterns and per-type value converters built once | `func_request_param_read`, `func_postgres_where_build`, `func_postgres_serialize` | Filtered read's SQL 25.6 → 16.7 µs |
| Parsed client IPs cached (4,096) | `func_middleware_ip_read` | `log_api` row 14.8 → 10.0 µs |
| One users query for the role, deactivated and deleted checks | `func_middleware_user_row_reader` | 3 queries → 1 |
| `last_active_at` written at most every 5 minutes, without moving `updated_at` | `func_user_last_active_update` | 259 KB → 1 KB of WAL per 1,000 page opens |
| SDKs imported only when configured; async clients only (Celery's send runs in a thread) | `func_client_*` | 251 → 152 MB per worker at startup |
| `client_http`'s transport (CA bundle, proxy settings) made on its first request | `func_client_http` | About 2 MB less per worker that never calls out |
| What startup built is frozen (`gc.freeze()`), so full garbage collections skip it | `main.py` lifespan | Full-collection pause 23–29 ms → under 0.5 ms |
| No asyncpg reset query on release; typed SQL (query runners, PgWeb, exports) is reset in the background before its connection goes back | `func_client_postgres`, `func_postgres_acquire_clean` | One round trip less per request (Azure: 102 → 61 ms) |
| Connections handed out first come, first served | `func_client_postgres` | p95 46 → 18 ms at 50 users |
| A transaction only when several statements must succeed together | `func_postgres_transaction_if` | 1 round trip instead of 3–5 per write |
| Bulk update through `unnest` (one array per column) | `func_postgres_update` | 1,000 rows 24.7 → 11.4 ms |
| One SQL text per statement: bound OFFSET, `= ANY($n)` for `in` | `func_postgres_where_build`, `func_postgres_page_*` | Mixed reads 1,510 → 1,200 µs, fewer Parse round trips |
| Cursor paging (`after`) with an index-friendly condition | `func_postgres_page_after_where` | Any page 0.2 ms on 5M rows, [below](#paging-numbers) |
| CSV export from one cursor in batches of 5,000, inline row formatting | `func_postgres_export` | 1M rows 13.9 → 11.1 s, flat memory |
| Gzip over 1 KB at level 1; compressed types pass through | `func_app_gzip_add` | 738 KB → 54 KB for 1,000 rows of 26 columns |
| Cached bodies stored gzipped and sent gzipped when accepted | response cache | `/info` hit +73% |
| Redis pool waits up to 5 s for a connection instead of a 503 | `func_client_redis` | 1,000 users: 28% errors → none |
| Page files stamped `?v=<fingerprint>` and cached a year | `func_app_page_response` | One request per page load instead of four |
| Schema sync reads the catalog once, one transaction | `func_postgres_schema_init` | Unchanged start 98 → 14 queries |
| PgWeb: one round trip per action, `COPY` for CSV, results serialised once | PgWeb | 10,000 rows 7.9 → 6.3 ms |
| Users-delete worker purges hourly, claims every 5 s | `script/worker_users_delete.py` | One purge an hour instead of 17,000 a day |

Measured and left out: `hiredis` (slower with redis-py's async client), orjson for request bodies (rounds integers above 64 bits), a list comprehension in `func_export_csv_row` (slower), `gc.set_threshold` tuning (young collections cost about 1.5 µs per request), jemalloc in the Docker image (not measurable here; glibc already returns argon2's 64 MiB block at once).

**Memory of an idle worker.** Each argon2 hash or verify (startup checks root's password; every login) takes its profile's block while it runs, freed after: 19 MiB with `config_password_hash_profile` `owasp` (the default), 64 MiB with `strong` (and with any hash made under it). Linux (glibc) maps every block over 32 MiB on its own and returns it when freed; macOS keeps it in its malloc cache, so on a Mac a `strong` worker shows about 150 MB where about 85 MB is in use (`MallocLargeCache=0` shows the real figure). The rest is mostly code: FastAPI, uvicorn and asyncpg about 64 MB, Atom's modules and routes about 11 MB. Several logins at once each take their block while they run.

## Paging numbers

5,000,000 rows, 50 per page, median of 7 runs (local PostgreSQL 18):

| Page (rows skipped) | `OFFSET`, `id desc` | cursor, `id desc` | `OFFSET`, `amount desc` | cursor, `amount desc` |
|---|---|---|---|---|
| 1 (0) | 0.19 ms | 0.17 ms | 0.18 ms | 0.18 ms |
| 1,000 (49,950) | 2.8 ms | 0.19 ms | 22.8 ms | 0.22 ms |
| 10,000 (499,950) | 28.4 ms | 0.18 ms | 234 ms | 0.21 ms |
| 100,000 (4,999,950) | 280 ms | 0.18 ms | 2,482 ms | 0.20 ms |

The condition's shape matters: `amount < $1 OR (amount = $1 AND id < $2)` gives the index no start (up to 3.2 s); `amount <= $1 AND (amount < $1 OR id < $2)` starts at the cursor (0.3 ms on every page).

## CPU per request

Server CPU time (`time.process_time`) over 3,000 in-process requests through the whole ASGI app, median of 7 rounds, before and after the 34.0.0 speed work (database work and network excluded):

| Route | Before | After |
|---|---|---|
| `/health` | 40.2 µs | 32.7 µs |
| `/info` (cached) | 51.5 µs | 40.0 µs |
| `/public/object-read` (cached) | 59.3 µs | 45.6 µs |
| `/private/object-read` (20 rows) | 311 µs | 285 µs |
| `/my/object-read` (20 rows) | 338 µs | 304 µs |
| `/my/object-create` (1 row) | 230 µs | 205 µs |
