# Benchmark

Measured throughput and latency of Atom 34.0.0 on one machine, the same routes written by hand in FastAPI for comparison, and every command needed to reproduce them. What each speed technique is, is in [performance.md](performance.md).

Atom is built for real-world business applications and already runs several production apps. Its requests include authentication, permission and tier checks, rate limiting, response caching and an API log, so the fair comparison is FastAPI with the same features written by hand. Plain FastAPI, which does none of that, is shown only as the floor: what this machine and stack can do at best.

## Setup

| | |
|---|---|
| Machine | Apple M5, 10 cores (4 performance + 6 efficiency), 24 GB, macOS 27.2 |
| Stack | Python 3.14.9, FastAPI 0.165.0, Starlette 1.10.0, uvicorn 0.54.0 with uvloop 0.23.0 and httptools 0.9.0, asyncpg 0.32.0, orjson 3.13.0, PyJWT 2.15.1, argon2-cffi 25.1.0 |
| Database | PostgreSQL 18.3 on the same machine, default settings (`shared_buffers` 128 MB, `max_connections` 100), a fresh throwaway database; Redis 8.6.2 only for the 10-worker runs |
| Data | Atom's `test` table (19 columns, 15 indexes): 10,000,000 rows plus 1,000,000 rows kept for the delete test, 2.8 GB; one role 2 user owns 10,000 of the 10M rows and the delete rows |
| Load | [oha](https://github.com/hatoo/oha) 1.16.0 on the same machine over loopback, keep-alive, `Accept-Encoding: gzip` |
| Method | Per route and concurrency: 3 s warm-up, then 5 rounds of 10 s, routes in alternating order each round; the median round's req/s and p50/p99 latency. 0 errors and 0 non-2xx in every published row |
| Server | 1 worker, pool of 10 connections; 10 workers with a pool of 8 each (80 of Postgres's 100). Atom's defaults otherwise (`log_api` on, 20 rows per read) |
| Quiet machine | No other server running. Before each phase the machine used 0.2–0.8 of its 10 cores at idle (desktop apps); during the published rounds, processes other than the server, oha and Postgres used 0.05–0.8 cores (two rows say where more) |

Concurrency stops at 100: macOS's listen backlog is 128 (`kern.ipc.somaxconn`), and at 200 connections opened at once both Atom and plain uvicorn get connection resets on one worker. With 10 workers, 200 users gave about the throughput of 100.

## Atom compared with FastAPI

The same endpoints in three apps, 1 worker and 10 workers, 100 users, req/s and p50 / p99 ms. All three use the same SQL, the same uvicorn, uvloop and orjson, gzip at level 1 over 1 KB, and a pool that skips asyncpg's reset query on release (Atom's default).

- **Plain FastAPI (floor)**: JWT decode, the query, orjson ([source](#plain-fastapi-floor)).
- **FastAPI + same features**: what Atom does on these routes, written by a competent FastAPI developer: JWT with the deleted, deactivated and role claims checked, the table's tier check and blocked columns, an in-memory rate limiter on every route, typed query params, request id and security headers, the 100 s in-memory response cache on the public read (stored gzipped), and one `log_api` row per request, buffered and inserted 1,000 at a time ([source](#fastapi--same-features)).
- **Atom**: the routes as shipped, default settings.

| 1 worker, 100 users | Plain FastAPI (floor) | FastAPI + same features | Atom |
|---|---|---|---|
| `/health` (no database) | 19,661 · 5.0 / 9.8 | 18,149 · 5.4 / 10.8 | 17,522 · 5.6 / 11.2 |
| `/public/object-read` (cached) | | 9,950 · 9.5 / 18.9 | 12,999 · 7.6 / 8.3 |
| `/private/object-read` (20 rows) | 4,297 · 5.0 / 115 | 2,963 · 33.3 / 56.5 | 3,402 · 28.7 / 61.1 |
| `/my/object-read` (owner's 20 rows) | 4,255 · 5.1 / 114 | 2,951 · 33.3 / 58.0 | 3,223 · 30.4 / 63.0 |
| `/my/object-create` (1 row) | 5,644 · 4.9 / 89.1 | 3,966 · 24.9 / 44.9 | 5,160 · 19.3 / 26.4 |

| 10 workers, 100 users | Plain FastAPI (floor) ¹ | FastAPI + same features | Atom |
|---|---|---|---|
| `/health` | 80,536 · 0.9 / 7.4 | 75,204 · 1.0 / 6.8 | 73,159 · 1.1 / 6.9 |
| `/public/object-read` (cached) ² | | 49,552 · 1.5 / 10.5 | 32,214 · 2.9 / 9.1 |
| `/private/object-read` | 13,838 · 4.4 / 46.9 | 9,840 · 9.6 / 22.6 | 13,321 · 5.0 / 63.2 |
| `/my/object-read` | 12,809 · 5.2 / 46.9 | 9,829 · 7.5 / 132 | 12,420 · 5.2 / 65.0 |
| `/my/object-create` | 12,448 · 4.6 / 60.0 | 10,535 · 4.9 / 75.9 | 13,413 · 5.2 / 43.7 |

¹ 3 rounds of 10 s instead of 5, the other settings the same.
² Not like for like: with several workers Atom refuses per-worker state and keeps the cache and rate limits in Redis (one round trip per hit), while the hand-written app keeps its cache per worker in memory.

Against the same features written by hand, 1 worker, 100 users:

| Endpoint | Atom |
|---|---|
| `/health` | 3% slower: Atom's middleware still looks up the route's settings and its request id and headers on a route that does nothing |
| Cached read | 31% faster: a hit is answered in the middleware with its stored gzip body, before FastAPI's routing and parameter parsing |
| Database read | 15% faster (`/private`), 9% (`/my`); p50 lower, p99 about the same |
| Create | 30% faster, and a lower p99 (26 vs 45 ms) |

Why the hand-written app is slower although it does the same work: it decodes the JWT on every request (35 µs here; Atom keeps verified tokens until they expire) and goes through FastAPI's dependency injection and query-parameter validation, which Atom's routes bypass (a direct call from a route table). With 10 workers the machine is the limit (servers, Postgres and oha share 10 cores), so Atom ends within 4% of the floor on reads and 8% ahead of it on creates. Atom's p99 on reads is close to the hand-written app's at 1 worker (61 vs 57 ms) and mixed at 10 (63 vs 23 ms on `/private`, 65 vs 132 ms on `/my`).

Against the floor: Atom does 11% fewer `/health` and 9% fewer creates per second on 1 worker, and 21–24% fewer reads, where its request costs about 60 µs more CPU (auth, checks, log row). The floor's p99 is high (89–115 ms) because asyncpg's default pool does not hand out connections in order, so some requests wait much longer; Atom's pool serves waiters first come, first served.

Turning the API log off (`config_is_log_api=false`) gives Atom 3,646 reads/s (+7%) and 5,586 creates/s (+8%) on 1 worker, 100 users.

## Atom, all routes

1 worker, req/s and p50 / p99 ms, by number of users.

| Route | 1 | 50 | 100 |
|---|---|---|---|
| `/health` | 9,646 · 0.10 / 0.13 | 15,855 · 3.0 / 6.1 | 17,522 · 5.6 / 11.2 |
| `/info` (cached) | 9,668 · 0.10 / 0.14 | 12,964 · 3.7 / 7.5 | 14,636 · 6.7 / 7.6 |
| `/public/object-read` (cached) | 8,165 · 0.12 / 0.23 | 11,632 · 4.1 / 8.2 | 12,999 · 7.6 / 8.3 |
| `/private/object-read`, 20 rows | 1,771 · 0.57 / 0.84 | 3,316 · 14.7 / 30.3 | 3,402 · 28.7 / 61.1 |
| `/my/object-read`, 20 rows | 1,667 · 0.61 / 0.88 | 3,155 · 15.6 / 34.4 | 3,223 · 30.4 / 63.0 |
| `/my/object-create`, 1 row | 1,840 · 0.53 / 0.90 | 4,997 · 9.9 / 13.2 | 5,160 · 19.3 / 26.4 |
| `/my/object-update`, 1 row (random of 10,000) | 1,546 · 0.52 / 2.2 | 4,995 · 9.8 / 14.4 | 4,960 · 19.6 / 27.3 |
| `/my/object-delete`, 1 row (random of 1M) ³ | 1,961 · 0.43 / 1.95 | 5,830 · 8.3 / 12.3 | 5,760 · 17.0 / 24.2 |
| `/private/table-column-groupby`, count by type of one owner's 10,000 rows ⁴ | 145 · 6.3 / 11.9 | 1,035 · 41.8 / 100 | 1,168 · 76.5 / 164 |
| `/private/object-read`, 1,000 rows ⁴ | 237 · 4.3 / 5.7 | 318 · 156 / 204 | 325 · 311 / 554 |

10 workers (100 users; Redis for the shared cache and rate limits): `/health` 73,159, `/info` 29,621, cached read 32,214, database reads 13,321 and 12,420, creates 13,413 req/s. One user at a time is no faster with 10 workers (the 1-user column above).

³ Each request deletes the id on a random line of a file of 1M ids, drawn with replacement: 510,600 of about 716,000 requests found their row, the rest ran the same `DELETE` and matched none.
⁴ Measured when other processes used 0.7–1.1 cores; both routes are limited by Postgres (groupby, server at 42% CPU) or by encoding 1,000 rows (9 KB gzipped).

One request at a time, median of 31 (login 9, groupby 5), on the 10M rows:

| Request | Time |
|---|---|
| `/admin/object-read`, 50 rows, first page | 1.05 ms |
| The same with the cursor (`after`) at row 1M / 5M / 9M / 9,999,950 | 1.15 / 1.16 / 1.17 / 1.19 ms |
| `page=200` (OFFSET 9,950, the most `config_page_offset_max` allows) | 5.0 ms |
| `/admin/table-column-groupby` by `type` over all 11M rows (full scan) | 515 ms |
| Login, `/auth/login-username-password` (argon2 verify + 1 query; measured with the `strong` profile, 64 MiB; the default `owasp` costs less) | 40 ms |
| Websocket message (save to `message`, pushed back to the sender) | 0.53 ms |
| Export 1,000,000 rows to CSV (`/admin/object-read-export`), 71 MB | 4.4 s (229,000 rows/s), first byte 43 ms, server memory +0–4 MB |
| The same gzipped, 7.4 MB | 4.7 s |

Most of the 19 columns are null in this data, so the CSV is smaller than a real table's; export time grows with the bytes per row.

Startup to the first answer: Atom 0.62 s (its schema check included), plain FastAPI 0.34 s. Memory of one worker after startup: Atom 154 MB RSS (128 MB macOS footprint), plain FastAPI 68 MB (48 MB). Under load RSS stayed between 95 and 165 MB for Atom; macOS compresses idle pages, so RSS readings move by tens of MB. About 67 MB of Atom's figure is the 64 MiB argon2 buffer of the startup root password check, which macOS malloc keeps after it is freed: with `MallocLargeCache=0` an idle Atom worker is about 85 MB RSS (61 MB footprint), so the real gap to plain FastAPI is about 17 MB ([performance.md](performance.md)).

## Limits

- One laptop, loopback network, Postgres and the load generator on the same cores as the server: absolute numbers are this machine's, comparisons hold only between rows measured here. Performance and efficiency cores make single-worker numbers vary by up to 30% when anything else is busy; the published rows were measured with the machine quiet, and runs with more background load were discarded.
- Postgres at default settings and with the whole table in the OS cache; a database on another host adds its round trip to every request (Atom makes one per read or create).
- The hand-written apps are short and do only what these routes need; a real FastAPI app with routers, middleware and dependencies would be slower than the floor shown, not faster.

## Reproduce

1. A throwaway database on a local PostgreSQL 18 (`createdb atom_bench`) and an env file, e.g. `~/bench/bench.env`, with `config_postgres_url_master` pointing at it and random `config_root_user_password` and `config_token_secret_key`. No `config_*` variable may be set in the shell: the environment wins over the file.
2. Start Atom once so it creates its tables: `ATOM_ENV_FILE=~/bench/bench.env PORT=8012 venv/bin/python main.py`.
3. Load the data:

   ```sql
   insert into test (created_by_id, title, type, status, rating)
   select 2 + g % 1000, 'title ' || g, (g % 5)::smallint, 1, (g % 100) / 10.0 from generate_series(1, 10000000) g;
   insert into test (created_by_id, title) select 2, 'delete pool ' || g from generate_series(1, 1000000) g;
   vacuum analyze test;
   ```

4. As `admin`, create the user that owns rows `created_by_id = 2` with `/admin/user-create` (`role` 2), then log it in with `/auth/login-username-password` and keep its access token as `$TOKEN`.
5. Each route, e.g.: `oha -z 10s -c 100 --no-tui -H "accept-encoding: gzip" -H "authorization: Bearer $TOKEN" "http://127.0.0.1:8012/my/object-read?table=test&limit=20"`. Create: `-m POST -H "content-type: application/json" -d '{"title":"load test"}' ".../my/object-create?table=test"`. Update: `-m PUT -Z bodies.txt` with one `{"id": <an id the user owns>, "title": "..."}` per line. Delete: `-m DELETE --urls-from-file urls.txt` with one `.../my/object-delete?table=test&ids=<id>` per line. Warm up 3 s, run 5 rounds alternating routes, take the median.
6. 10 workers: add `config_uvicorn_workers=10`, `config_postgres_pool_max_size=8`, `config_redis_url_api_response`, `config_redis_url_ratelimiter` and `config_redis_url_user_state` (a throwaway Redis database), and `config_api` as JSON: Atom's own `config_api` with every `"mode": "inmemory"` changed to `"redis"`.
7. The websocket: `/my/message-socket` is off by default; turn it on with `config_api` (its `is_active` removed) for that run.
8. The comparison apps below: `BENCH_DSN=<the database URL> BENCH_SECRET=<config_token_secret_key> BENCH_RESET=0 venv/bin/uvicorn plain:app --port 8013 --no-access-log --timeout-keep-alive 250` (add `--workers 10` and `BENCH_POOL=8` for 10 workers); the features app the same with `features:app`. Atom's own `script/load_test.py` runs the core routes without oha ([performance.md](performance.md#measure)).
9. Drop the database when done.

### Plain FastAPI (floor)

```python
import os, asyncpg, jwt, orjson
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Response
from fastapi.middleware.gzip import GZipMiddleware

SECRET = os.environ["BENCH_SECRET"]

async def _noop(): return None

@asynccontextmanager
async def lifespan(app):
    kw = {} if os.environ.get("BENCH_RESET", "1") == "1" else {"reset": lambda conn: _noop()}
    app.state.pool = await asyncpg.create_pool(os.environ["BENCH_DSN"], min_size=1, max_size=int(os.environ.get("BENCH_POOL", "10")), **kw)
    yield
    await app.state.pool.close()

app = FastAPI(lifespan=lifespan, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=1)

def ok(message): return Response(orjson.dumps({"status": 1, "message": message}), media_type="application/json")
def fail(code, message): return Response(orjson.dumps({"status": 0, "message": message}), status_code=code, media_type="application/json")
def user_id(request):
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "): return None
    try: payload = jwt.decode(auth[7:], SECRET, algorithms=["HS256"])
    except jwt.PyJWTError: return None
    return orjson.loads(payload["data"])["id"] if payload.get("type") == "access" else None
def limit_of(request):
    limit = int(request.query_params.get("limit", 100))
    if not 1 <= limit <= 10000: raise ValueError("limit")
    return limit
def page(records, limit):
    rows = [dict(r) for r in records[:limit]]
    return {"obj_list": rows, "after": str(rows[-1]["id"]) if len(records) > limit else None}

@app.get("/health")
async def health(): return ok("ok")

@app.get("/private/object-read")
async def private_read(request: Request):
    if user_id(request) is None: return fail(401, "token required")
    limit = limit_of(request)
    async with request.app.state.pool.acquire() as conn: records = await conn.fetch('SELECT * FROM "test" ORDER BY "id" DESC LIMIT $1', limit + 1)
    return ok(page(records, limit))

@app.get("/my/object-read")
async def my_read(request: Request):
    uid = user_id(request)
    if uid is None: return fail(401, "token required")
    limit = limit_of(request)
    async with request.app.state.pool.acquire() as conn: records = await conn.fetch('SELECT * FROM "test" WHERE "created_by_id" = $1 ORDER BY "id" DESC LIMIT $2', uid, limit + 1)
    return ok(page(records, limit))

@app.post("/my/object-create")
async def my_create(request: Request):
    uid = user_id(request)
    if uid is None: return fail(401, "token required")
    body = orjson.loads(await request.body())
    if not isinstance(body.get("title"), str): return fail(400, "title required")
    async with request.app.state.pool.acquire() as conn: new_id = await conn.fetchval('INSERT INTO "test" ("title", "created_by_id") VALUES ($1, $2) RETURNING "id"', body["title"], uid)
    return ok({"id": new_id})
```

### FastAPI + same features

```python
import asyncio, gzip, ipaddress, os, random, time
import asyncpg, jwt, orjson
from contextlib import asynccontextmanager
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.gzip import GZipMiddleware

SECRET = os.environ["BENCH_SECRET"]
TIER = {"public": {"read": {"test"}}, "private": {"read": {"test"}}, "my": {"read": {"test"}, "create": {"test"}}}
READ_BLOCKED = {"test": {"public": [], "private": [], "my": []}}
COLUMNS = {"test": {"type", "title", "description", "slug", "code", "email", "tags", "rating", "status", "address", "metadata"}}    # writable columns
ROLES = {1, 2}
API_ID = {"/public/object-read": 40, "/private/object-read": 54, "/my/object-read": 26, "/my/object-create": 25}    # Atom's ids, so log rows match
METHOD = {"GET": 1, "POST": 2, "PUT": 3, "PATCH": 4, "DELETE": 5}
HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"), (b"referrer-policy", b"strict-origin-when-cross-origin"), (b"x-xss-protection", b"0"), (b"strict-transport-security", b"max-age=31536000")]
LOG_BUFFER, LOG_MAX, LOG_SEC = [], 1000, 60
RATE, RATE_LIMIT, RATE_WINDOW = {}, 1_000_000, 60
CACHE, CACHE_TTL = {}, 100

async def log_flush(pool):
    global LOG_BUFFER
    rows, LOG_BUFFER = LOG_BUFFER, []
    if not rows: return
    await pool.execute('INSERT INTO log_api (created_by_id, api_id, method, status_code, response_time_ms, response_type, ip_address, request_id) SELECT * FROM unnest($1::bigint[], $2::smallint[], $3::smallint[], $4::smallint[], $5::int[], $6::smallint[], $7::inet[], $8::text[])', *zip(*rows))
async def log_loop(pool):
    while True:
        await asyncio.sleep(LOG_SEC); await log_flush(pool)

@asynccontextmanager
async def lifespan(app):
    async def keep(conn): return None
    app.state.pool = await asyncpg.create_pool(os.environ["BENCH_DSN"], min_size=1, max_size=int(os.environ.get("BENCH_POOL", "10")), reset=keep)
    task = asyncio.create_task(log_loop(app.state.pool)); app.state.tasks = set()
    yield
    task.cancel(); await log_flush(app.state.pool); await app.state.pool.close()

app = FastAPI(lifespan=lifespan, openapi_url=None)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=1)

def log_middleware(asgi):
    async def run(scope, receive, send):
        if scope["type"] != "http": return await asgi(scope, receive, send)
        start, rid, state = time.perf_counter(), f"{random.getrandbits(64):016x}", {"status": None}
        scope.setdefault("state", {})["user_id"] = None
        async def send_wrapped(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]; message["headers"] = [*message.get("headers", []), *HEADERS, (b"x-request-id", rid.encode())]
            await send(message)
        await asgi(scope, receive, send_wrapped)
        if (api_id := API_ID.get(scope["path"])) is not None:
            LOG_BUFFER.append((scope["state"].get("user_id"), api_id, METHOD.get(scope["method"]), state["status"], int((time.perf_counter() - start) * 1000), scope["state"].get("response_type", 1), ipaddress.ip_address(scope["client"][0]), rid))
            if len(LOG_BUFFER) >= LOG_MAX:
                t = asyncio.create_task(log_flush(scope["app"].state.pool)); scope["app"].state.tasks.add(t); t.add_done_callback(scope["app"].state.tasks.discard)
    return run
app.add_middleware(log_middleware)

def ok(message): return Response(orjson.dumps({"status": 1, "message": message}), media_type="application/json")

def rate_check(key):
    now, item = time.time(), RATE.get(key)
    if item and item[1] > now:
        if item[0] >= RATE_LIMIT: raise HTTPException(429, "rate limit exceeded")
        item[0] += 1
    else: RATE[key] = [1, now + RATE_WINDOW]

def user(request: Request) -> dict:
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "): raise HTTPException(401, "token required")
    try: payload = jwt.decode(auth[7:], SECRET, algorithms=["HS256"])
    except jwt.PyJWTError: raise HTTPException(401, "invalid token") from None
    u = orjson.loads(payload["data"])
    if payload.get("type") != "access": raise HTTPException(401, "access token required")
    if u.get("deleted_at") or u.get("deactivated_at"): raise HTTPException(403, "account inactive")
    if u.get("role") not in ROLES: raise HTTPException(403, "role not allowed")
    request.scope["state"]["user_id"] = u["id"]
    rate_check((request.url.path, u["id"]))
    return u

def table_check(table, tier, action):
    if table not in TIER[tier].get(action, ()): raise HTTPException(403, f"table {table} is not open to {tier} {action}")
    return READ_BLOCKED.get(table, {}).get(tier, [])

def limit_of(limit):
    if not 1 <= limit <= 10000: raise HTTPException(400, "limit must be 1-10000")
    return limit

async def read(pool, table, blocked, limit, owner=None):
    where, args = ('WHERE "created_by_id" = $1 ', [owner]) if owner is not None else ("", [])
    async with pool.acquire() as conn: records = await conn.fetch(f'SELECT * FROM "{table}" {where}ORDER BY "id" DESC LIMIT ${len(args) + 1}', *args, limit + 1)
    rows = [{k: v for k, v in r.items() if k not in blocked} for r in records[:limit]] if blocked else [dict(r) for r in records[:limit]]
    return {"obj_list": rows, "after": orjson.dumps([str(rows[-1]["id"])]).decode() if len(records) > limit else None}

@app.get("/health")
async def health(): return ok("ok")

@app.get("/public/object-read")
async def public_read(request: Request, table: str, limit: int = 100):
    rate_check((request.url.path, request.client.host))
    key = request.url.query
    if (hit := CACHE.get(key)) and hit[0] > time.time():
        request.scope["state"]["response_type"] = 3
        if "gzip" in request.headers.get("accept-encoding", ""): return Response(hit[2], media_type="application/json", headers={"content-encoding": "gzip", "vary": "accept-encoding"})
        return Response(hit[1], media_type="application/json")
    blocked = table_check(table, "public", "read")
    body = orjson.dumps({"status": 1, "message": await read(request.app.state.pool, table, blocked, limit_of(limit))})
    CACHE[key] = (time.time() + CACHE_TTL, body, gzip.compress(body, 1)); request.scope["state"]["response_type"] = 2
    return Response(body, media_type="application/json")

@app.get("/private/object-read")
async def private_read(request: Request, table: str, limit: int = 100, u: dict = Depends(user)):
    return ok(await read(request.app.state.pool, table, table_check(table, "private", "read"), limit_of(limit)))

@app.get("/my/object-read")
async def my_read(request: Request, table: str, limit: int = 100, u: dict = Depends(user)):
    return ok(await read(request.app.state.pool, table, table_check(table, "my", "read"), limit_of(limit), owner=u["id"]))

@app.post("/my/object-create")
async def my_create(request: Request, table: str, u: dict = Depends(user)):
    table_check(table, "my", "create")
    obj = orjson.loads(await request.body())
    if not isinstance(obj, dict) or not obj: raise HTTPException(400, "object required")
    if bad := [k for k in obj if k not in COLUMNS[table]]: raise HTTPException(400, f"{bad[0]}: not writable")
    cols = [*obj, "created_by_id"]
    sql = f'INSERT INTO "{table}" ({",".join(f"{chr(34)}{c}{chr(34)}" for c in cols)}) VALUES ({",".join(f"${i + 1}" for i in range(len(cols)))}) RETURNING id'
    async with request.app.state.pool.acquire() as conn: new_id = await conn.fetchval(sql, *obj.values(), u["id"])
    return ok([new_id])
```
