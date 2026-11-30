# import
import asyncio
import functools
import gzip
import hmac
import ipaddress
import itertools
import random
import re
import sys
import time
import traceback
from typing import Any
from urllib.parse import urlencode
import asyncpg
import httpx
import jwt.exceptions
from fastapi import Request
from fastapi import Response
from fastapi import responses
from fastapi.routing import APIRoute
from starlette.routing import compile_path
from starlette.routing import Match
from .api import func_api_error
from .api import func_api_route_split
from .client import func_client_check
from .postgres_crud import func_postgres_create
from .postgres_schema import func_postgres_buffer_limit_read
from .postgres_schema import func_postgres_column_regex_read
from .redis import func_redis_key
from .request import func_request_bool_parse
from .request import func_request_form_close
from .runtime import func_runtime_error_record

# function
def func_middleware_body_limit(*, scope: dict, receive: Any, config_request_body_max_kb: int, config_request_form_max_kb: int) -> Any:
    """Wrap receive so a request body over its limit is refused with 413 before it fills memory: config_request_form_max_kb for multipart uploads (files go to disk past 1 MB), config_request_body_max_kb for everything else (JSON is held in memory, and parsing it takes several times its size). A declared Content-Length over the limit is refused before any of the body is read; a body without one is counted as it arrives."""
    headers = dict(scope.get("headers") or [])
    limit = (config_request_form_max_kb if headers.get(b"content-type", b"").startswith(b"multipart/form-data") else config_request_body_max_kb) * 1024
    try: declared = int(headers.get(b"content-length", b"0"))
    except ValueError: declared = 0
    received = 0
    async def receive_limited():
        nonlocal received
        if declared > limit: raise func_api_error(message=f"request body too large, limit {limit // 1024} KB", status_code=413)
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > limit: raise func_api_error(message=f"request body too large, limit {limit // 1024} KB", status_code=413)
        return message
    return receive_limited

def func_middleware_active_check(*, is_active: bool = True) -> None:
    """Check whether current API endpoint is active/enabled."""
    if not is_active: raise func_api_error(message="API endpoint is disabled", status_code=404)

def func_middleware_auth_check(*, user_dict: dict, api_route: str | None, auth: list | tuple | None) -> dict:
    """Check the caller's credential against the route's auth list and return the caller (request.state.user): [] is public, where only an access token or an API key identifies the caller (a refresh or 2FA token is {}: it proves no session); "jwt" accepts an access token (/my/token-refresh only a refresh token); "api_key" accepts an API key, within its scopes (config_api keys "METHOD /path") when it has any; api_route is the request's config_api key."""
    if not auth: return user_dict if isinstance(user_dict, dict) and user_dict.get("_token_type") in ("access", "api_key") else {}
    if not user_dict: raise func_api_error(message="authorization missing", status_code=401)
    credential = user_dict.get("_token_type") if isinstance(user_dict, dict) else None
    if credential == "api_key":
        if "api_key" not in auth: raise func_api_error(message="api_key not allowed on this route", status_code=401)
        scopes = user_dict.get("_api_key_scopes")
        if scopes and api_route not in scopes: raise func_api_error(message="api key scopes do not include this route", status_code=403)
        return user_dict
    if "jwt" not in auth: raise func_api_error(message="jwt not allowed on this route", status_code=401)
    if api_route == "POST /my/token-refresh":
        if credential != "refresh": raise func_api_error(message="refresh token required", status_code=401)
    elif credential != "access":
        raise func_api_error(message="access token required", status_code=401)
    return user_dict

def func_middleware_user_row_reader(*, client_postgres: asyncpg.Pool | None, user_dict: dict) -> Any:
    """One users-row read per request, shared by the role, deactivated and deleted checks: the first check that needs the database runs it, the others reuse the row."""
    row = {}
    async def read():
        if "value" not in row:
            func_client_check(client=client_postgres, name="postgres")
            async with client_postgres.acquire() as conn:
                rows = await conn.fetch("select role, permissions, deactivated_at, deleted_at from users where id=$1", user_dict["id"])
            if not rows: raise func_api_error(message="user not found", status_code=401)
            row["value"] = rows[0]
        return row["value"]
    return read

async def func_middleware_user_state_read(*, mode: str, user_dict: dict, column: str, redis_key: str, client_postgres: asyncpg.Pool | None, client_redis: Any, cache_users: dict, config_redis_cache_ttl_sec: int, user_row_read: Any = None) -> Any:
    """Read one users column (role, deactivated_at or deleted_at) for the role, deactivated and deleted checks in the route's mode: redis (cached for config_redis_cache_ttl_sec under redis_key), realtime (the users row), inmemory (the startup cache, the row when missing) or token (the claim); "absent" when the token or cache lacks it."""
    async def fetch(): return (await (user_row_read or func_middleware_user_row_reader(client_postgres=client_postgres, user_dict=user_dict))())[column]
    if mode == "redis":
        func_client_check(client=client_redis, name="redis")
        cache_key = func_redis_key(client_redis=client_redis, key=f"""cache:user:{redis_key}:{user_dict["id"]}""")
        cached_val = await client_redis.get(cache_key)
        if cached_val is not None: return None if cached_val == b"None" else cached_val    # stored as str(value): a null column is b"None"
        value = await fetch()
        await client_redis.set(cache_key, str(value), ex=config_redis_cache_ttl_sec)
        return value
    if mode == "realtime": return await fetch()
    if mode == "inmemory":
        value = cache_users.get(user_dict["id"], "absent")
        return await fetch() if value == "absent" else value
    if mode == "token": return user_dict.get(column, "absent")
    raise func_api_error(message=f"invalid mode: {mode}, allowed: redis, realtime, inmemory, token", status_code=500)

async def func_middleware_user_status_check(*, user_dict: dict, user_check: dict | None, column: str, client_postgres: asyncpg.Pool | None, client_redis: Any, cache_users: dict, config_redis_cache_ttl_sec: int, user_row_read: Any = None) -> None:
    """Refuse a deactivated (column deactivated_at) or deleted (column deleted_at) user: 403, reading the column in the route's user_check_deactivated or user_check_deleted mode (cache_users: cache_users_deactivated or cache_users_deleted)."""
    if column not in ("deactivated_at", "deleted_at"): raise func_api_error(message=f"invalid user status column: {column}", status_code=500)
    if not user_check or not user_dict or not (mode := user_check.get("mode")): return
    status = await func_middleware_user_state_read(mode=mode, user_dict=user_dict, column=column, redis_key="active" if column == "deactivated_at" else "deleted_at", client_postgres=client_postgres, client_redis=client_redis, cache_users=cache_users, config_redis_cache_ttl_sec=config_redis_cache_ttl_sec, user_row_read=user_row_read)
    if status == "absent": raise func_api_error(message=f"missing {column}", status_code=500)
    if status is not None: raise func_api_error(message=f"account {column.removesuffix('_at')}", status_code=403)

async def func_middleware_role_check(*, user_dict: dict, user_check_role: dict | None, client_postgres: asyncpg.Pool | None, client_redis: Any, cache_users_role: dict, config_redis_cache_ttl_sec: int, user_row_read: Any = None) -> None:
    """Allow only the route's roles (403 otherwise), reading the user's role in the route's config_api mode."""
    if not user_check_role: return
    if not user_dict: raise func_api_error(message="authorization missing", status_code=401)
    roles = {int(role) for role in user_check_role.get("roles", [])}
    user_role = await func_middleware_user_state_read(mode=user_check_role.get("mode"), user_dict=user_dict, column="role", redis_key="role", client_postgres=client_postgres, client_redis=client_redis, cache_users=cache_users_role, config_redis_cache_ttl_sec=config_redis_cache_ttl_sec, user_row_read=user_row_read)
    if user_role == "absent": raise func_api_error(message="user role missing", status_code=500)
    if user_role is None or user_role == "": raise func_api_error(message="user role is null", status_code=403)
    if not isinstance(user_role, int):
        try:
            user_role = int(user_role)
        except Exception:
            raise func_api_error(message="invalid user role type", status_code=403) from None
    if user_role not in roles: raise func_api_error(message="access denied", status_code=403)

async def func_middleware_permission_check(*, user_dict: dict, user_check_permission: dict | None, api_id: int | None, user_row_read: Any = None) -> None:
    """Allow the route only to users whose permissions (users.permissions) hold its permission id; no role is exempt, admins included.
    The id is the route's config_api id, nothing else.
    mode token reads them from the token; realtime from the users row (user_row_read, shared with the role checks), so a revoked permission stops at once."""
    if not user_check_permission: return
    if not user_dict: raise func_api_error(message="authorization missing", status_code=401)
    mode = user_check_permission.get("mode")
    if mode not in ("token", "realtime"): raise func_api_error(message=f"invalid mode: {mode}, allowed: token, realtime", status_code=500)
    permission_id = api_id
    if permission_id is None: raise func_api_error(message="permission denied", status_code=403)
    if mode == "realtime":
        if user_row_read is None: raise func_api_error(message="user row reader missing", status_code=500)
        permissions = (await user_row_read())["permissions"]
    else: permissions = user_dict.get("permissions", "absent")
    if permissions == "absent": raise func_api_error(message="user permissions missing from token", status_code=500)
    if int(permission_id) not in (permissions or []): raise func_api_error(message="permission denied", status_code=403)

RATELIMITER_INMEMORY_KEY_MAX = 100000    # in-memory rate limit counters per worker between the 300 s sweeps: callers from many addresses can't grow memory past it

def func_middleware_ratelimiter_trim(*, cache_ratelimiter: dict, now: float) -> None:
    """Make room in a full in-memory rate limiter: drop the expired counters, and when that frees under a tenth, the oldest tenth too (one scan per many new callers, not one per request)."""
    expired = [key for key, item in cache_ratelimiter.items() if item["expire_at"] <= now]
    for key in expired: del cache_ratelimiter[key]
    if len(expired) < RATELIMITER_INMEMORY_KEY_MAX // 10:
        for key in list(itertools.islice(cache_ratelimiter, RATELIMITER_INMEMORY_KEY_MAX // 10)): del cache_ratelimiter[key]

async def func_middleware_ratelimiter_check(*, client_redis: Any, rate_limit: dict | None = None, api_id: int, identifier: str, cache_ratelimiter: dict) -> None:
    """Check and enforce API rate limits using either Redis or in-memory storage: rate_limit is the route's {"mode", "limit", "window_sec"}, counted per config_api entry (api_id: each method of a path its own) and caller."""
    if not rate_limit: return
    mode, limit, window = rate_limit.get("mode"), rate_limit.get("limit", 0), rate_limit.get("window_sec", 0)
    limit, window = int(limit), int(window)
    if limit <= 0 or window <= 0: return
    cache_key = func_redis_key(client_redis=client_redis if mode == "redis" else None, key=f"ratelimiter:{api_id}:{identifier}")
    if mode == "redis":
        func_client_check(client=client_redis, name="redis")
        # one atomic round trip: count the request and give a new (or expiry-less) key its window
        current_count = await client_redis.eval("local count = redis.call('INCR', KEYS[1]) if count == 1 or redis.call('TTL', KEYS[1]) == -1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end return count", 1, cache_key, window)
        if int(current_count) > limit: raise func_api_error(message="ratelimiter exceeded", status_code=429)
    elif mode == "inmemory":
        now = time.time()
        item = cache_ratelimiter.get(cache_key)
        if item and item["expire_at"] > now:
            if item["count"] + 1 > limit:
                raise func_api_error(message="ratelimiter exceeded", status_code=429)
            item["count"] += 1
        else:
            if item is None and len(cache_ratelimiter) >= RATELIMITER_INMEMORY_KEY_MAX: func_middleware_ratelimiter_trim(cache_ratelimiter=cache_ratelimiter, now=now)
            cache_ratelimiter[cache_key] = {"count": 1, "expire_at": now + window}
    else:
        raise func_api_error(message=f"invalid ratelimiter mode: {mode}, allowed: redis, inmemory", status_code=500)

def func_middleware_postgres_select(*, client_postgres_dict: dict, cache_postgres_schema_dict: dict, is_connection_param: bool, connection: str | None) -> tuple:
    """Pick the request's PostgreSQL pool and schema cache: master, or ?connection= on routes flagged is_connection_param."""
    if connection and not is_connection_param: raise func_api_error(message="connection not allowed on this route", status_code=400)
    name = connection or "master"
    if name not in client_postgres_dict and name != "master": raise func_api_error(message=f"connection '{name}' not found", status_code=404)
    return client_postgres_dict.get(name), cache_postgres_schema_dict.get(name, {})

def func_middleware_query_flag(*, api_cfg: dict, query_params: dict, name: str) -> bool:
    """A middleware query flag (?is_background=true, ?is_disable_cache=true): honoured only on a route whose config_api entry opts in ("<name>": True), so no caller detaches work or skips the cache of a route that did not ask for it; sent elsewhere: 400."""
    if not func_request_bool_parse(value=query_params.get(name), default=False): return False
    if api_cfg.get(name) is not True: raise func_api_error(message=f"{name} is not enabled on this route (config_api {name}: True)", status_code=400)
    return True

async def func_middleware_api_cache(*, mode: str, api_id: int, path: str, query_params: dict, cache: dict | None = None, client_redis: Any = None, user_id: int = 0, cache_api_response: dict = None, cache_api_response_bytes: dict = None, response: Any = None, is_gzip_accepted: bool = False, config_api_cache_inmemory_max_kb: int = 102400, is_disable_cache: bool = False) -> Any:
    """Get or set middleware API cache for a request, keyed by its config_api entry (api_id), path, query and user (is_disable_cache: neither, func_middleware_query_flag). Bodies are stored gzipped with their media type, which the hit is served with; a hit is sent still gzipped when the client accepts gzip (no decompress, fewer bytes). The inmemory cache holds at most config_api_cache_inmemory_max_kb of stored bodies per worker: over it, the oldest entries are dropped (they are read from the route again on their next request). cache_api_response_bytes ({"total": n}) keeps the stored size, so a set does not re-add every entry; without it the size is counted."""
    if mode not in ("get", "set"): raise func_api_error(message=f"invalid cache operation: {mode}, allowed: get, set", status_code=500)
    cfg = cache or {}
    cache_mode, ttl, is_user_cache = cfg.get("mode"), int(cfg.get("ttl_sec", 0)), cfg.get("is_per_user") is True
    is_enabled = not is_disable_cache and bool(cfg) and bool(cache_mode) and ttl > 0
    if mode == "set" and not is_enabled: return response
    if mode == "get" and not is_enabled: return None
    if cache_api_response is None: cache_api_response = {}
    uid = user_id if is_user_cache else 0
    key = func_redis_key(client_redis=client_redis if cache_mode == "redis" else None, key=f"cache:api:{api_id}:{path}?{urlencode(sorted(query_params.items()))}:{uid}")    # encoded, so a value holding & or = cannot match another query
    if mode == "get":
        if cache_mode == "redis":
            raw = await client_redis.get(key)
            media_type, _, data = raw.partition(b"\n") if raw else (b"", b"", None)    # stored as "<media type>\n<gzip body>"
            media_type = media_type.decode("latin-1")
        else: data, media_type = (item["data"], item["media_type"]) if (item := cache_api_response.get(key)) and item["expire_at"] > time.time() else (None, None)
        if not data: return None
        if is_gzip_accepted: return Response(content=data, status_code=200, media_type=media_type, headers={"x-cache": "hit", "content-encoding": "gzip"})
        return Response(content=gzip.decompress(data), status_code=200, media_type=media_type, headers={"x-cache": "hit"})
    body = getattr(response, "body", None) or b"".join([chunk async for chunk in response.body_iterator])
    comp = gzip.compress(body, compresslevel=1)    # stored as raw bytes: level 1 is several times faster than the default 9 for JSON of this size
    media_type = response.headers.get("content-type") or response.media_type or "application/json"    # the hit is served with the route's own type
    if cache_mode == "redis": await client_redis.set(key, media_type.encode("latin-1") + b"\n" + comp, ex=ttl)
    else:
        size = cache_api_response_bytes if cache_api_response_bytes is not None else {"total": sum(len(item["data"]) for item in cache_api_response.values())}
        if (old := cache_api_response.pop(key, None)): size["total"] -= len(old["data"])    # a re-set entry counts as the newest
        cache_api_response[key] = {"data": comp, "media_type": media_type, "expire_at": time.time() + ttl}
        size["total"] += len(comp)
        while size["total"] > config_api_cache_inmemory_max_kb * 1024: size["total"] -= len(cache_api_response.pop(next(iter(cache_api_response)))["data"])    # dicts keep insertion order: the first is the oldest
    response = Response(content=body, status_code=response.status_code, media_type=response.media_type, headers=dict(response.headers))
    response.is_cache_set = True
    return response

async def func_middleware_api_background(*, scope: dict, request: Request, config_background_task_max: int) -> Any:
    """Run the route's endpoint in a background task and return 202 at once; 503 while config_background_task_max tasks are still running (each holds its body and runs work nobody waits for).

    The endpoint is called directly: this task outlives the request, so it cannot go through the app's normal call chain.
    The middleware runs before routing, so the route is matched here the way Starlette's router does (its path parameters included).
    """
    task_set = scope["app"].state.runtime_request_background_tasks    # its own set: Atom's internal background work never fills the cap
    if len(task_set) >= config_background_task_max: raise func_api_error(message="too many background tasks running, try again later", status_code=503)
    route, child_scope = next(((r, child) for r in scope["app"].state.func_app_route_list(app=scope["app"]) if isinstance(r, APIRoute) and (found := r.matches(scope))[0] == Match.FULL for child in (found[1],)), (None, None))
    if route is None: raise func_api_error(message="is_background is not supported on this path", status_code=400)
    scope, body_bytes = {**scope, **child_scope}, await request.body()
    async def receive(): return {"type": "http.request", "body": body_bytes}
    async def task():
        request = Request(scope=scope, receive=receive)
        try:
            await route.endpoint(request=request)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            func_runtime_error_record(runtime_error_count=scope["app"].state.runtime_error_count, key="background_task", error=e)
        finally:
            await func_request_form_close(request=request)
    task_obj = asyncio.create_task(task())
    task_set.add(task_obj)
    task_obj.add_done_callback(task_set.discard)
    return responses.JSONResponse(status_code=202, content={"status": 1, "message": "added in background"})

@functools.lru_cache(maxsize=4096)
def func_middleware_ip_read(*, value: str) -> tuple:
    """(the address as text, whether it is private or loopback) of an IP string, or (None, False) when it is not one; parsed once per address (an LRU of 4,096), since the same few proxies and clients send every request."""
    try: ip = ipaddress.ip_address(value)
    except ValueError: return None, False
    return str(ip), ip.is_private or ip.is_loopback

def func_middleware_client_ip(*, request: Request) -> Any:
    """Real client IP: the last X-Forwarded-For entry when the connection comes from a private (proxy) address, else the connection IP."""
    connection_ip = request.client.host if request.client else None
    header = request.headers.get("x-forwarded-for")
    if not header or not connection_ip or not func_middleware_ip_read(value=connection_ip)[1]: return connection_ip
    # The last entry is the one the proxy added; earlier entries are whatever the client sent.
    value = header.split(",")[-1].strip()
    if value.startswith("["): value = value[1:value.find("]")] if "]" in value else value[1:]
    elif value.count(":") == 1: value = value.split(":")[0]
    return func_middleware_ip_read(value=value)[0] or connection_ip

def func_middleware_ip_allow_check(*, client_ip: str | None, ip_allow: list) -> None:
    """Route key ip_allow: refuse a caller whose real IP (func_middleware_client_ip) is in none of the listed addresses or CIDR ranges: 403."""
    try: ip = ipaddress.ip_address(client_ip or "")
    except ValueError: raise func_api_error(message="caller ip not allowed", status_code=403) from None
    if not any(ip in ipaddress.ip_network(item, strict=False) for item in ip_allow): raise func_api_error(message="caller ip not allowed", status_code=403)

def func_middleware_token_verify_check(*, request: Request, token_verify: dict, secret: str | None) -> None:
    """Route key token_verify: refuse a request whose header or query value (token_verify in, name) is not the secret (a config_ setting set in .env): 403, compared in constant time; 500 when the secret is not set."""
    if not secret: raise func_api_error(message=f"token secret not set: {token_verify['secret']}", status_code=500)
    where = token_verify.get("in", "header")
    name = token_verify.get("name") or ("x-webhook-token" if where == "header" else "token")
    value = request.headers.get(name) if where == "header" else request.query_params.get(name)
    if not value or not hmac.compare_digest(str(value).encode(), str(secret).encode()): raise func_api_error(message="invalid token", status_code=403)

def _redact_error_message(message):
    message = re.sub(r"(\b[a-z][a-z0-9+.-]*://)[^/\s@]+@", r"\1[REDACTED]@", message, flags=re.IGNORECASE)
    message = re.sub(r"\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", message, flags=re.IGNORECASE)
    return re.sub(r"((?:password|passwd|secret|token|api[_-]?key|access[_-]?key|sig)\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s&;,]+)", r"\1[REDACTED]", message, flags=re.IGNORECASE)


def _error_column(pattern: str, text: str | None, suffix: str, fallback: str) -> str:
    """A database error's column (pattern's first group in text) as words plus suffix, or fallback when the text names none."""
    found = re.findall(pattern, text or "")
    return found[0].replace("_", " ") + suffix if found else fallback

ERROR_RULES = (
    (asyncpg.exceptions.UniqueViolationError, lambda e: _error_column(r"\((.*?)\)=", e.detail, " already exists", "duplicate value"), None),
    (asyncpg.exceptions.CheckViolationError, lambda e: re.sub(r"^constraint_|_regex$", "", e.constraint_name or "").replace("_", " ") + " invalid", None),
    (asyncpg.exceptions.ForeignKeyViolationError, lambda e: _error_column(r"\((.*?)\)=", e.detail, " invalid reference", "invalid reference"), None),
    (asyncpg.exceptions.NotNullViolationError, lambda e: _error_column(r"\"(.*?)\"", e.message, " required", "missing required field"), None),
    (asyncpg.exceptions.InvalidTextRepresentationError, "invalid database input text format", None),
    (asyncpg.exceptions.NumericValueOutOfRangeError, "invalid database input numeric range", None),
    (asyncpg.exceptions.StringDataRightTruncationError, "invalid database input string truncation", None),
    (asyncpg.exceptions.DeadlockDetectedError, "database conflict deadlock detected", 409),
    (asyncpg.exceptions.SerializationError, "database conflict serialization error", 409),
    ((asyncpg.exceptions.CannotConnectNowError, asyncpg.exceptions.TooManyConnectionsError, asyncpg.exceptions.ConnectionDoesNotExistError), "database unavailable", 503),
    (asyncpg.PostgresError, "database request failed", None),
    (asyncpg.exceptions.InterfaceError, "database unavailable", 503),
    ((ConnectionError, TimeoutError), "service unavailable", 503),    # asyncio.TimeoutError is TimeoutError: an HTTP, AI or database call that did not answer
    ("botocore.exceptions.ClientError", lambda e: f"""cloud service error: {e.response.get("Error", {}).get("Code", "Unknown")}""", None),
    (("redis.exceptions.ConnectionError", "redis.exceptions.TimeoutError"), "cache service unavailable", 503),
    ("redis.exceptions.RedisError", "cache service error", 500),
    (jwt.exceptions.ExpiredSignatureError, "authentication token expired", 401),
    (jwt.exceptions.InvalidSignatureError, "authentication token signature invalid", 401),
    (jwt.exceptions.DecodeError, "authentication token malformed", 401),
    (jwt.exceptions.PyJWTError, "authentication token invalid", 401),
    (httpx.HTTPStatusError, lambda e: f"external api error: {e.response.status_code}", 502),
    (httpx.RequestError, "external service request failed", 502),
)    # (exception types, message or message(exception), status or None for the exception's own / 400), first match wins: a subclass before its parent. "module.Name" types are SDKs imported
     # only when their client opens (botocore, redis), looked up in sys.modules, so no such error can exist before its module is loaded

def func_middleware_error_rule(*, exception: Exception) -> tuple | None:
    """(message, status or None) of the first ERROR_RULES row exception matches, or None."""
    for types, message, status in ERROR_RULES:
        resolved = tuple(item if isinstance(item, type) else getattr(sys.modules.get(item.rpartition(".")[0]), item.rpartition(".")[2], None) for item in (types if isinstance(types, tuple) else (types,)))
        if isinstance(exception, tuple(item for item in resolved if item)): return (message(exception) if callable(message) else message), status
    return None

def func_middleware_api_response_error(*, exception: Exception, is_traceback: bool, sentry_dsn: str, request_id: str | None = None) -> tuple:
    """Central API error handler: formats database, client, and system exceptions into a standard JSON response.
    Known failures map through ERROR_RULES (their own message and status); a plain Exception or ValueError (Atom's and a project's own messages), or one with a status_code (func_api_error), is its message with that status (400 by default);
    any other type (a bug, an SDK or OS error, whose text may hold hosts, paths or URLs) is 500 "internal server error", its real message (redacted) only in the server log and log_api.error.
    Returns (the message to log, the response)."""
    status_code = exception.status_code if isinstance(getattr(exception, "status_code", None), int) else 400
    if rule := func_middleware_error_rule(exception=exception): error_msg, status_code = rule[0], rule[1] or status_code
    elif type(exception) in (Exception, ValueError) or isinstance(getattr(exception, "status_code", None), int): error_msg = str(exception)
    else: error_msg, status_code = "internal server error", 500
    error_msg = _redact_error_message(error_msg)
    # a full traceback only for server errors (5xx); a client error (4xx: bad token, invalid input) is one line; the log keeps the real message
    if is_traceback and status_code >= 500: traceback.print_tb(exception.__traceback__)
    logged = (_redact_error_message(str(exception)) or error_msg) if status_code >= 500 else error_msg    # the server log and log_api.error keep the real message of a server error
    if is_traceback: print(f"{status_code} {type(exception).__name__}: {logged}" + (f" (request {request_id})" if request_id else ""), file=sys.stderr)
    if sentry_dsn:
        import sentry_sdk
        sentry_sdk.capture_exception(exception, tags={"request_id": request_id} if request_id else None)
    return logged, responses.JSONResponse(status_code=status_code, content={"status": 0, "message": error_msg})

LOG_QUERY_SECRET = re.compile(r"password|passwd|secret|token|authorization|credential|api.?key|access.?key|signature|(?:^|_)(?:otp|code|dsn|sql|url|urls|filter|payload|question|sig)(?:$|_)", re.IGNORECASE)    # query keys that may carry credentials or whole payloads: their values are redacted
LOG_DETAIL_SECRET = re.compile(r"password|passwd|secret|token|authorization|cookie|credential|api.?key|access.?key|signature|(?:^|[_-])(?:otp|sig)(?:$|[_-])", re.IGNORECASE)
LOG_DETAIL_JSON_FIELD = re.compile(r'("((?:[^"\\]|\\.)*)"\s*:\s*)("(?:[^"\\]|\\.)*"|-?\d[\d.eE+-]*)')
LOG_DETAIL_XML_FIELD = re.compile(r"(<([\w.:-]+)[^>]*>)([^<]*)(</\2>)")

def func_middleware_log_detail_is_text(*, content_type: str) -> bool:
    """A body worth keeping, by its Content-Type (RFC 9110 8.3): JSON (application/json, +json), XML (application/xml, +xml), text/* and multipart/mixed (several text parts, as some SOAP and EDI gateways reply). Not CSV exports, event streams, forms (they may hold passwords), uploads or files."""
    media_type = content_type.split(";")[0].strip().lower()
    if media_type in ("text/csv", "text/event-stream"): return False
    return media_type in ("application/json", "application/xml", "multipart/mixed") or media_type.endswith(("+json", "+xml")) or media_type.startswith("text/")

def func_middleware_log_detail_header(*, headers: Any) -> dict:
    """Headers for log_api as one JSON object: names in lower case, repeated ones joined with ", ", secrets masked (Authorization, Cookie, Set-Cookie, keys, tokens)."""
    header = {}
    for key, value in headers:
        key, value = (key.decode("latin-1"), value.decode("latin-1")) if isinstance(key, bytes) else (key, value)
        key = key.lower()
        header[key] = "[REDACTED]" if LOG_DETAIL_SECRET.search(key) else (f"{header[key]}, {value}" if key in header else value)
    return header

def func_middleware_log_detail_start(*, scope: dict, receive: Any, config_log_api_detail_max_kb: int, config_is_log_api_detail_mask: bool = False) -> tuple:
    """For config_is_log_api_detail: wrap receive so a text request body (JSON, XML, text) is copied (up to config_log_api_detail_max_kb) as the route reads it; returns (receive, detail)."""
    headers = dict(scope.get("headers") or [])
    detail = {"max_bytes": config_log_api_detail_max_kb * 1024, "is_mask": config_is_log_api_detail_mask, "request_type": headers.get(b"content-type", b"").decode("latin-1"), "request": bytearray(), "request_size": 0, "response_type": "", "response_header": None, "response": bytearray(), "response_size": 0, "is_response_text": False}
    is_request_text = func_middleware_log_detail_is_text(content_type=detail["request_type"])
    async def receive_copied():
        message = await receive()
        if message["type"] == "http.request":
            body = message.get("body", b"")
            detail["request_size"] += len(body)
            if is_request_text and len(detail["request"]) < detail["max_bytes"]: detail["request"] += body[:detail["max_bytes"] - len(detail["request"])]
        return message
    return receive_copied, detail

def func_middleware_log_detail_send(*, message: dict, detail: dict) -> None:
    """For config_is_log_api_detail: keep the response headers and copy a text response body (up to the limit) as it is sent; other types (CSV exports, files) and already-compressed bodies are not copied."""
    if message["type"] == "http.response.start":
        headers = message.get("headers", [])
        detail["response_header"] = func_middleware_log_detail_header(headers=headers)
        detail["response_type"] = detail["response_header"].get("content-type", "")
        detail["is_response_text"] = func_middleware_log_detail_is_text(content_type=detail["response_type"]) and "content-encoding" not in detail["response_header"]
    elif message["type"] == "http.response.body":
        body = message.get("body", b"")
        detail["response_size"] += len(body)
        if detail["is_response_text"] and len(detail["response"]) < detail["max_bytes"]: detail["response"] += body[:detail["max_bytes"] - len(detail["response"])]

def func_middleware_log_detail_body(*, body: bytearray, size: int, content_type: str, is_text: bool, max_bytes: int, is_mask: bool = False) -> str | None:
    """One body for log_api: text as sent (with is_mask, secret JSON fields and XML elements masked: about 2-5 ms for 64 KB), cut at the limit with a note; any other type only named; None when empty."""
    if not size: return None
    if not is_text: return f"[skipped: {content_type.split(';')[0].strip() or 'no content-type'}, {size} bytes]"
    text = bytes(body).decode("utf-8", errors="replace")
    if is_mask:
        text = LOG_DETAIL_JSON_FIELD.sub(lambda m: f'{m.group(1)}"[REDACTED]"' if LOG_DETAIL_SECRET.search(m.group(2)) else m.group(0), text)
        text = LOG_DETAIL_XML_FIELD.sub(lambda m: f"{m.group(1)}[REDACTED]{m.group(4)}" if LOG_DETAIL_SECRET.search(m.group(2).split(":")[-1]) else m.group(0), text)
    return text if size <= max_bytes else f"{text}…[cut at {max_bytes // 1024} KB of {size} bytes]"

def func_middleware_log_detail_row(*, request: Request, detail: dict) -> dict:
    """The detail columns of one log_api row: the full query string and request and response headers (secret names always masked: a few keys, no cost), the request and response bodies."""
    query_param = urlencode([(key, "[REDACTED]" if LOG_QUERY_SECRET.search(key) else value) for key, value in request.query_params.multi_items()])
    return {"query_param": query_param, "request_header": func_middleware_log_detail_header(headers=request.headers.items()), "response_header": detail["response_header"], "request_body": func_middleware_log_detail_body(body=detail["request"], size=detail["request_size"], content_type=detail["request_type"], is_text=func_middleware_log_detail_is_text(content_type=detail["request_type"]), max_bytes=detail["max_bytes"], is_mask=detail["is_mask"]), "response_body": func_middleware_log_detail_body(body=detail["response"], size=detail["response_size"], content_type=detail["response_type"], is_text=detail["is_response_text"], max_bytes=detail["max_bytes"], is_mask=detail["is_mask"])}

def func_middleware_api_user_check_fill(*, config_api: dict, config_api_global_user_check_deleted: str | None, config_api_global_user_check_deactivated: str | None) -> dict:
    """config_api with the global deleted and deactivated checks added to every route that needs a credential (a non-empty auth) and doesn't set its own; a route's own key wins, None included (no check). Built once at startup."""
    filled = {}
    for path, cfg in config_api.items():
        if isinstance(cfg, dict) and cfg.get("auth"):
            cfg = dict(cfg)
            for key, mode in (("user_check_deleted", config_api_global_user_check_deleted), ("user_check_deactivated", config_api_global_user_check_deactivated)):
                if mode and key not in cfg: cfg[key] = {"mode": mode}
        filled[path] = cfg
    return filled

def func_middleware_api_lookup_read(*, config_api: dict) -> tuple:
    """The request lookup of config_api, built once at startup for func_middleware_api_config: ({path: {method: (key, entry)}}, [(compiled pattern, {method: (key, entry)})] for paths with parameters such as /page/{name}). HEAD gets GET's (key, entry): Starlette runs the GET route for it. WS keys stay out (the middleware sees only HTTP)."""
    by_path = {}
    for key, cfg in config_api.items():
        method, path = func_api_route_split(key=key)
        if method is None or method == "WS": continue
        by_method = by_path.setdefault(path, {})
        by_method[method] = (key, cfg)
        if method == "GET": by_method["HEAD"] = by_method["GET"]
    return {path: by_method for path, by_method in by_path.items() if "{" not in path}, [(compile_path(path)[0], by_method) for path, by_method in by_path.items() if "{" in path]

def func_middleware_route_path(*, scope: dict) -> str:
    """The path the router matches: scope path without the ASGI root_path (uvicorn --root-path puts it in front), as Starlette strips it, so config_api (auth, checks, log) is looked up by the same path the route runs on."""
    path, root_path = scope["path"], scope.get("root_path", "")
    if not root_path or not path.startswith(root_path) or path[len(root_path):len(root_path) + 1] not in ("", "/"): return path
    return path[len(root_path):] or "/"

API_CONFIG_NONE = (None, {})    # not a route: no key, no entry

def func_middleware_api_config(*, path: str, method: str, cache_config_api_path: dict, cache_config_api_template: list) -> tuple:
    """This request's (config_api key, entry): the exact path's entry for the method first (two dict lookups, no new string: every ordinary route), else the first route with path parameters that has the method and matches (/page/monitor → "GET /page/{name}"), else (None, {}) (not a route, or a method the path doesn't answer: the router answers 404 or 405)."""
    by_method = cache_config_api_path.get(path)
    if by_method is not None and (found := by_method.get(method)) is not None: return found
    for pattern, by_method in cache_config_api_template:
        if (found := by_method.get(method)) is not None and pattern.match(path): return found
    return API_CONFIG_NONE

def func_middleware_log_ip(*, request: Request) -> str | None:
    """The client IP for log_api.ip_address (inet): the address when it is one, else None (a test client or a Unix socket names no address; one bad value would fail the whole buffered batch)."""
    value = func_middleware_client_ip(request=request)
    return func_middleware_ip_read(value=value)[0] if value else None

LOG_METHOD = {"GET": 1, "POST": 2, "PUT": 3, "PATCH": 4, "DELETE": 5}    # log_api.method's codes (its int_mapping in config.py)
LOG_RESPONSE_TYPE = {"direct": 1, "cache_set": 2, "cache_hit": 3, "background": 4, "error": 5}    # log_api.response_type's codes (its int_mapping in config.py)

async def func_middleware_log_api_write(*, app_state: Any, request: Request, api_id: int, response_type: str, status_code: int | None, start: float, error: str | None, detail: dict | None = None) -> None:
    """Buffer one log_api row for a finished request to a config_api route: its id (the path's name comes from /info's int_mapping), method and response type as codes, status, time, IP, error and request id;
    the query string, headers and bodies only with config_is_log_api_detail. Skipped when read-only or no log_api database; write errors are counted, never raised."""
    if app_state.config_is_read_only or not getattr(app_state, "client_postgres_log_api", None): return
    try: await func_postgres_create(client_postgres=app_state.client_postgres_log_api, client_postgres_conn=None, client_password_hasher=app_state.client_password_hasher, cache_postgres_schema=app_state.cache_postgres_schema_dict.get(app_state.cache_log_api_database, {}), buffer_postgres=app_state.buffer_postgres_log_api, buffer_rows_max=app_state.config_buffer_rows_max, buffer_full_mode="drop_oldest", runtime_error_count=app_state.runtime_error_count, is_trusted=True, column_regex=func_postgres_column_regex_read(app_state=app_state, table="log_api", connection=app_state.cache_log_api_database), buffer_limit=func_postgres_buffer_limit_read(app_state=app_state, table="log_api", connection=app_state.cache_log_api_database), mode="buffer", table="log_api", connection=app_state.cache_log_api_database, obj_list=[{"created_by_id": request.state.user.get("id") if getattr(request.state, "user", None) else None, "api_id": api_id, "method": LOG_METHOD.get(request.method), "response_type": LOG_RESPONSE_TYPE[response_type], "ip_address": func_middleware_log_ip(request=request), "status_code": status_code, "response_time_ms": int((time.perf_counter() - start) * 1000), "error": error, "request_id": getattr(request.state, "request_id", None)} | (func_middleware_log_detail_row(request=request, detail=detail) if detail is not None else {})])
    except Exception as e: func_runtime_error_record(runtime_error_count=app_state.runtime_error_count, key="log_api_write", error=e, print_every=100)

REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{8,64}")    # an incoming x-request-id kept as it is

def func_middleware_request_id(*, headers: Any) -> str:
    """This request's id: the caller's or proxy's x-request-id when it is a plain token (8-64 letters, digits, . _ -), else a new random one. Sent back as x-request-id, written to log_api and printed with errors, so a reported failure leads to its log row."""
    incoming = headers.get("x-request-id")
    return incoming if incoming and REQUEST_ID_PATTERN.fullmatch(incoming) else f"{random.getrandbits(64):016x}"    # an id to find a log row, not a secret: the fast generator saves a system call per request

SECURITY_HEADERS = ((b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"), (b"referrer-policy", b"strict-origin-when-cross-origin"), (b"x-xss-protection", b"0"))
SECURITY_HEADERS_PROD = (*SECURITY_HEADERS, (b"strict-transport-security", b"max-age=31536000"))    # production is served over HTTPS: browsers keep to it for a year

def func_middleware_security_headers(*, headers: list, is_prod: bool = False) -> list:
    """Return ASGI response headers with the baseline security headers added (HSTS too when is_prod, config_is_prod), keeping any the route already set."""
    present = {key.lower() for key, _ in headers}
    return list(headers) + [(key, value) for key, value in (SECURITY_HEADERS_PROD if is_prod else SECURITY_HEADERS) if key not in present]
