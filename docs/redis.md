# Redis

Optional Redis connections: one per built-in role, plus any a project adds. Each is on only when its URL is set in `.env`.

## Connections

Every `config_redis_url_<name>` in `.env` fills `config_redis_url_dict["<name>"]`; at startup Atom opens one client per entry in `app.state.client_redis_dict` and closes them at shutdown. Atom's roles:

| Setting | Client | Used for |
|---|---|---|
| `config_redis_url_api_response` | `client_redis_dict["api_response"]` | Response cache, `"cache": {"mode": "redis", ...}` |
| `config_redis_url_user_state` | `client_redis_dict["user_state"]` | `user_check_role` / `_deactivated` / `_deleted` with `"mode": "redis"` |
| `config_redis_url_ratelimiter` | `client_redis_dict["ratelimiter"]` | `"rate_limit": {"mode": "redis", ...}` |
| `config_redis_url_queue` | `client_redis_dict["queue"]` | Redis queue producer and consumer ([queue.md](queue.md)) |
| `config_redis_url_<name>` | `client_redis_dict["<name>"]` | A project's own use |

- A role is never a fallback for another: startup refuses a route using a Redis mode whose role URL is missing (`config_api uses redis <name> but config_redis_url_<name> is missing`). A misspelt role is just an unused project connection, so the route fails startup the same way. A Redis URL setting without a name after `config_redis_url_` stops startup.
- One server can hold every role (`redis://host:6379/0`, `/1`, ...); separate servers isolate the workloads. `rediss://user:password@host:6380/0` for TLS and auth.
- Each client holds up to 100 connections per worker; when all are busy a command waits up to 5 s for one. Connecting and each reply are bounded by 5 s too, so a Redis that stops answering fails requests with 503 instead of holding them.
- No fallback between modes: a Redis error fails the request (a Redis rate limit never lets a call through silently). Choose `inmemory`, `token` or `realtime` in `config_api` for checks that must not depend on Redis.

## Project Redis connections

```python
# .env: config_redis_url_sessions=redis://localhost:6379/4
redis = request.app.state.client_redis_dict["sessions"]
await redis.set(f"session:{request.state.user['id']}", "active", ex=3600)
```

## Keys

Cache, user-state and rate-limit keys start with the app's master database name (`shop:`), so apps sharing one Redis never read each other's keys (Azure Managed Redis has only database 0); without a master database there is no prefix. Queue lists are not prefixed.

| Key | Role | Expiry |
|---|---|---|
| `{app}:cache:api:{api id}:{path}?{sorted query}:{user id or 0}` | api_response | the route's `cache.ttl_sec` |
| `{app}:cache:user:role:{id}`, `...:active:{id}`, `...:deleted_at:{id}` | user_state | `config_redis_cache_ttl_sec` (3600) |
| `{app}:ratelimiter:{api id}:{user id or client IP}` | ratelimiter | the route's `rate_limit.window_sec` |
| `<task>`, `<task>_processing`, `<task>_failed`, `<task>_consumer` | queue | none (the lock 60 s) |

- Cache: responses are stored gzip-compressed; `is_per_user` puts the user id in the key. `?is_disable_cache=true` skips it only on routes that opt in (`"is_disable_cache": True`; Atom's: the `/private` and `/admin` groupby and distinct routes; elsewhere 400), so an anonymous caller cannot bypass the cache shielding a public read.
- User state: a miss reads `users` and stores the value; changes show after the TTL. Use `realtime` where a block must apply at once.
- Rate limit: one atomic `INCR` that sets the window's expiry on the first hit; past the limit, 429 `ratelimiter exceeded`. `inmemory` counts per process, so its real limit grows with every worker and instance.

## Operations

- Cache and rate-limit servers may evict (bounded memory); a queue server must not, since an evicted job is lost. Keep the queue on its own server in production.
- A local run uses a local Redis, never a shared one. Never flush a shared Redis on deploy: Atom needs no flush.
