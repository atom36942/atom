# Benchmark

Measured numbers, with Atom's default settings unless a row says otherwise, and how to reproduce them. Each run was warmed up and repeated; comparisons are medians of alternating runs. What each technique is, is in [performance.md](performance.md).

| | |
|---|---|
| Machine | Apple M5 (4 performance + 6 efficiency cores), 24 GB, macOS 26.6 |
| Stack | Python 3.14.9, FastAPI 0.162.0, uvicorn 0.54.0, asyncpg 0.32.0, PostgreSQL 18.3, Redis 8.6.2 |
| Data | Atom's `test` table: 1,000,000 rows (683 MB), then 10,000,000 (6.2 GB); 1,000 users |
| Load | [oha](https://github.com/hatoo/oha) on the same machine, 3 s warm-up, 10–30 s per run |
| Default run | 1 worker, Postgres pool of 10, 50 users, 20 rows per read, `log_api` on |

## Atom 34.0.0, before and after its speed work

The same laptop and release, before and after the request path, SQL text, export and import changes. Fresh local database (PostgreSQL 18.3 defaults), `test` at 1.2–1.5M rows for load and 10M for paging and export; 50 users, 3 alternating rounds of 10 s, median, `Accept-Encoding: gzip`, 0 errors. Another busy process used one core during both runs.

| Load, 1 worker, 50 users | Before | After | |
|---|---|---|---|
| `/info` (cached) | 11,534 req/s, p50 4.2 ms | 13,727 req/s, p50 3.5 ms | +19% |
| `/public/object-read` (cached) | 10,496 req/s, p50 4.6 ms | 12,176 req/s, p50 4.0 ms | +16% |
| `/private/object-read` (database, 20 rows) | 3,136 req/s, p50 15.6 ms | 3,438 req/s, p50 14.2 ms | +10% |
| `/my/object-read` (owner's 20 rows) | 2,855 req/s, p50 17.0 ms | 3,247 req/s, p50 15.1 ms | +14% |
| `/my/object-create` (1 row) | 4,478 req/s, p50 11.0 ms | 5,011 req/s, p50 9.9 ms | +12% |

| One request at a time (median of 30; bulk 7) | Before | After |
|---|---|---|
| `/my/object-create` 1 / 10 / 100 rows | 0.65 / 1.27 / 4.4 ms | 0.55 / 0.78 / 4.3 ms |
| `/admin/object-read` 50 rows, cursor at row 9,000,000 of 10M | 0.84 ms (1.2M rows) | 0.69 ms |
| `/admin/object-read` 50 rows, `page=200` | 2.05 ms | 2.03 ms |
| Export 1,000,000 rows, 19 columns, 263 MB | 13.9 s, CPU 12.8 s, +7 MB | 11.1 s, CPU 10.0 s, +8 MB |
| Reads with random pages and `in` lists of 1–60 ids | 1,510 µs | about 1,200 µs |
| Startup to first answer / memory after startup | 0.70 s / 164 MB | 0.64 s / 154 MB |

In-process Python CPU per request fell 16–24% on cached and small routes and 9–11% on database routes ([performance.md](performance.md#cpu-per-request)).

## Earlier releases (historical)

The sections below were measured on Atom 7.1–8.0 and are kept as evidence of the design; the code has only become faster since.

### Headline

| What | Result |
|---|---|
| Cached route, 4 workers | 23,626 req/s, p50 4.1 ms |
| Database read / create, 1 worker | 2,561 / 4,429 req/s, p50 8 / 5 ms |
| 1,000 users, 4 workers | 20,468 cached req/s, 7,326 reads/s, 10,665 creates/s, 0 errors |
| 10M rows vs 1M | same speed (2,717 vs 2,675 reads/s); page at row 9,000,000 in 0.87 ms |
| Export 1M rows (269 MB CSV) | 10.6 s, first byte after 2 ms, server memory +1 MB |
| 1,000 rows | 327 KB → 9 KB gzipped |
| 300 MB request body | `413` in 55 ms; memory stays at 175 MB |
| Real cloud, 1 worker, over the internet | 56–59 ms per read or create (about 4 ms server); 260 reads/s, 355 creates/s |

### Workers

Shared state in Redis, 100 users, req/s:

| Route | 1 | 2 | 4 | 8 workers |
|---|---|---|---|---|
| `/info` (cached) | 8,119 | 14,109 | 23,626 | 19,121 |
| `/public/object-read` (cached) | 7,611 | 14,157 | 21,407 | 22,905 |
| `/public/object-read` (database) | 2,662 | 5,236 | 6,657 | 6,830 |
| `/my/object-read` | 2,544 | 5,037 | 6,460 | 5,939 |
| `/my/object-create` | 4,419 | 7,874 | 6,986 | 11,656 |

Near-linear up to the 4 performance cores; beyond that the load client and Postgres compete for CPU.

### Compared with other stacks

The same two endpoints (read the caller's 20 newest rows, insert one), 1 worker, pool of 10, 50 users. "Same features" is hand-written FastAPI + asyncpg doing Atom's per-request work (JWT, validated params, owner filter, request id, security headers, gzip, a buffered API log), written efficiently. "50 ms away" puts toxiproxy (25 ms each way) before Postgres.

| Stack | Reads/s | Creates/s | One read, 50 ms away | Reads/s, 50 ms away |
|---|---|---|---|---|
| Atom | 2,643 | 4,442 | 55 ms | 182 |
| FastAPI + asyncpg, same features | 2,865 | 4,176 | 108 ms | 94 |
| FastAPI + asyncpg, no features | 3,507 | 5,224 | 107 ms | 94 |
| FastAPI + SQLAlchemy 2 async, no features | 727 | 2,049 | 163 ms | 63 |

Locally Atom and the same-features app are even. With a remote database Atom is 2× hand-written FastAPI and 3× SQLAlchemy, because it makes one round trip per request (no pool reset query, no transaction around single statements).

### Techniques, on and off

| Technique | Off | On | Gain |
|---|---|---|---|
| Owner index, a user whose 100 rows are the oldest of 1M | 61 req/s, p50 813 ms | 2,523 req/s, p50 8.7 ms | 41× |
| Response cache, `/public/object-read` | 2,675 req/s | 8,040 (redis) / 11,792 (inmemory) | 4.4× |
| Cursor instead of OFFSET at row 9,000,000 (SQL) | 3.2–9.2 s | 0.05 ms | >60,000× |
| Redis pool that waits, 1,000 users, 4 workers | 11,378 req/s, 28% `503` | 20,468 req/s, 0 errors | 1.8× |
| Buffered creates, 100 users | 4,429 req/s, p95 76 ms | 5,674 req/s, p95 17.6 ms | +28% |
| Route lookup table | 2,347 req/s | 2,561 req/s | +9% |
| gzip: `/info` / 100 rows / 1,000 rows | 26.7 / 32.8 / 327 KB | 7.6 / 1.2 / 9.2 KB | 3.5× / 28× / 35× smaller |
| First-come-first-served connections, 50 / 200 users | p95 46 / 242 ms | p95 18 / 91 ms | throughput within 4% |

Optional settings on `/my/object-read` (default 2,561 req/s): `config_is_log_api=false` 2,814 (+10%); user checks in `token` or `inmemory` mode free; in `realtime` mode 2,370 (−7%); in `redis` mode 2,026 (−21%).

### One request at a time

Median of 30 (bulk 7) on 10M rows; remote = database 50 ms away.

| Request | Local | Remote |
|---|---|---|
| `/my/object-read`, 20 rows | 0.72 ms | 56 ms |
| `/my/object-create`, 1 row | 0.70 ms | 56 ms |
| create / update / delete 100 rows | 4.5 / 4.7 / 1.1 ms | 65 / 62 / 56 ms |
| create / update / delete 1,000 rows | 33 / 33 / 4.2 ms | 85 / 85 / 59 ms |
| Login (argon2 + 1 query) | 50 ms | 105 ms |

Queue: `POST /my/object-create?broker=redis`, 100 users: the API accepted 3,508 req/s (p50 27 ms) and one `consumer_redis` wrote 2,468 rows/s.

### Real cloud deployment

One worker on a small cloud app service, managed PostgreSQL 16 in the same region, called over the internet (about 50 ms), 200,000 rows. Server time from `log_api.response_time_ms`.

| Request | Total | Server |
|---|---|---|
| `/my/object-read`, 20 rows | 56 ms | 4 ms |
| create / update / delete 1,000 rows | 166 / 184 / 62 ms | |
| Cursor page at row 0 / 100,000 | 58 / 57 ms | |
| Export 100,000 rows (27 MB) | 7.6 s, first byte 171 ms | 4.0 s |
| Login | 432 ms | 231 ms |

Under load (0 errors) one worker settled at about 260 reads/s and 355 creates/s from 25 users on; at 10 users every route was limited by the internet.

## Reproduce

1. A separate PostgreSQL 18 and Redis (not a project's). Start Atom once against them (`ATOM_ENV_FILE=<local.env> venv/bin/python main.py`, with no `config_*` variable in the shell, since the environment wins over the file) so it creates its tables.
2. Load data with SQL: `insert into test (created_by_id, title) select 3 + g % 1000, 'title ' || g from generate_series(1, 1000000) g`, then `vacuum analyze test`.
3. Create a role 2 user with `/admin/user-create`, log in, use its token.
4. `oha -z 15s -c 50 -H "authorization: Bearer <token>" -H "accept-encoding: gzip" "http://127.0.0.1:8000/my/object-read?table=test&limit=20"`: warm up 3 s, 3+ alternating runs, median. `venv/bin/python -m script.load_test` gives comparable figures without oha.
5. On/off: change one setting in `.env` or `config_extend.py`, or drop one index, then restore it.
6. Database 50 ms away: `toxiproxy-cli create -l 127.0.0.1:5433 -u 127.0.0.1:5432 pg`, a `latency=25` toxic each way, Atom on port 5433.
7. Remote: deploy one worker, load rows with SQL, run the same `oha` commands, read server time from `log_api`, then delete the test rows.
