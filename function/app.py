# import
import asyncio
import functools
import importlib.util
import inspect
import os
import pathlib
import re
import shutil
import time
from decimal import Decimal
from typing import Any
import orjson
from fastapi import FastAPI
from fastapi.encoders import decimal_encoder
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.routing import iter_route_contexts
from starlette.requests import Request
from starlette.responses import Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
from starlette.datastructures import State
from starlette.routing import Match
from .clickhouse import func_clickhouse_schema_read
from .postgres_metadata import func_postgres_cache_read
from .postgres_metadata import func_postgres_schema_read

# function
async def func_app_cache_refresh(*, app_state: State) -> None:
    """Read the caches that follow the databases onto app_state: each Postgres and ClickHouse schema, then master's config rows and users' role, deactivated and deleted (func_postgres_cache_read).
    Startup and /admin/cache-sync both call it, so a cache added here is refreshed by both."""
    app_state.cache_postgres_schema_dict = {name: await func_postgres_schema_read(client_postgres=pool) for name, pool in app_state.client_postgres_dict.items()}
    app_state.cache_clickhouse_schema_dict = {name: await func_clickhouse_schema_read(client_clickhouse=client) for name, client in (getattr(app_state, "client_clickhouse_dict", None) or {}).items()}
    caches = await func_postgres_cache_read(client_postgres=app_state.client_postgres_dict.get("master"), is_config_table="config" in app_state.cache_postgres_schema_dict.get("master", {}), config_cache_rows_max_config=app_state.config_cache_rows_max_config, config_cache_rows_max_users_role=app_state.config_cache_rows_max_users_role, config_cache_rows_max_users_deactivated=app_state.config_cache_rows_max_users_deactivated, config_cache_rows_max_users_deleted=app_state.config_cache_rows_max_users_deleted)
    for name, cache in caches.items(): setattr(app_state, name, cache)

def func_app_state_values(*, app_state: Any) -> dict:
    """Every value on app_state as a dict ({"config_x": ..., "client_x": ...}): Starlette's State keeps them in _state, a plain namespace (tests, scripts) in its own attributes."""
    return getattr(app_state, "_state", None) or vars(app_state)

def func_app_route_list(*, app: FastAPI) -> list:
    """Every route the app serves. FastAPI 0.137+ keeps each included router as one nested entry in app.routes, so flatten them.

    Atom includes routers without an extra prefix, so each original route's path is the full request path.
    """
    return [context.original_route for context in iter_route_contexts(app.routes)]

def _response_json_default(value: Any) -> Any:
    """orjson fallback: Decimal as FastAPI writes it (int when whole, else float), anything else through jsonable_encoder."""
    return decimal_encoder(value) if isinstance(value, Decimal) else jsonable_encoder(value)

def func_app_response_json(*, content: Any, status_code: int = 200) -> Response:
    """Encode a route's return value with orjson, matching FastAPI's default JSON output.

    orjson writes dates itself (same ISO text as FastAPI, without a Python call per value); Decimal and types orjson lacks, plus dataclasses, go through _response_json_default.
    Anything orjson still refuses (e.g. integers above 64 bits) falls back to FastAPI's own encoding.
    """
    try: body = orjson.dumps(content, default=_response_json_default, option=orjson.OPT_NON_STR_KEYS | orjson.OPT_PASSTHROUGH_DATACLASS)
    except (TypeError, orjson.JSONEncodeError): return JSONResponse(content=jsonable_encoder(content), status_code=status_code)
    return Response(content=body, status_code=status_code, media_type="application/json")

def func_app_endpoint_json_wrap(*, endpoint: Any, status_code: int | None) -> Any:
    """Wrap a route so a returned dict or list is encoded by func_app_response_json; FastAPI skips its slower encoding for a returned Response."""
    if getattr(endpoint, "__atom_json_wrapped__", False): return endpoint
    def to_response(result):
        return result if isinstance(result, Response) else func_app_response_json(content=result, status_code=status_code or 200)
    if inspect.iscoroutinefunction(endpoint):
        @functools.wraps(endpoint)
        async def wrapper(*args, **kwargs): return to_response(await endpoint(*args, **kwargs))
    else:
        @functools.wraps(endpoint)
        def wrapper(*args, **kwargs): return to_response(endpoint(*args, **kwargs))
    wrapper.__atom_json_wrapped__ = True
    return wrapper

def func_app_router_add(*, app: FastAPI, router_dir: Any, router_order: dict) -> None:
    """Load core routers in configured order, then optional sibling router_extend modules."""
    router_dir = pathlib.Path(router_dir)
    directories = [(router_dir, router_order)]
    if router_dir.name == "router":
        directories.append((router_dir.with_name("router_extend"), {}))
    for directory, order in directories:
        router_paths = sorted(directory.glob("*.py"), key=lambda path: (order.get(path.stem, 100), path.stem))
        for router_path in router_paths:
            if router_path.name.startswith(("_", ".")): continue
            spec = importlib.util.spec_from_file_location(f"{directory.name}.{router_path.stem}", router_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            if not hasattr(module, "router"): continue
            for route in module.router.routes:
                if isinstance(route, APIRoute) and route.response_model is None: route.endpoint = func_app_endpoint_json_wrap(endpoint=route.endpoint, status_code=route.status_code)
            app.include_router(module.router)

def func_app_sentry_init(*, config_sentry_dsn: str, config_sentry_traces_sample_rate: float = 0.05):
    """Initialize Sentry SDK monitoring if DSN is configured: every error is sent; config_sentry_traces_sample_rate of requests are traced (and profiled)."""
    if not config_sentry_dsn: return None
    if isinstance(config_sentry_traces_sample_rate, bool) or not isinstance(config_sentry_traces_sample_rate, (int, float)) or not 0 <= config_sentry_traces_sample_rate <= 1: raise Exception("config_sentry_traces_sample_rate must be a number from 0 to 1")
    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    return sentry_sdk.init(dsn=config_sentry_dsn, integrations=[FastApiIntegration()], traces_sample_rate=config_sentry_traces_sample_rate, profile_session_sample_rate=1.0, profile_lifecycle="trace", data_collection={"user_info": False, "cookies": {"mode": "off"}})

async def func_app_extend_run(*, app_state: State, name: str) -> Any:
    """Call the project's optional func_extend or func_extend_shutdown (function_extend/) with app_state; sync or async; None when not defined."""
    extend_function = getattr(app_state, name, None)
    if extend_function is None: return None
    result = extend_function(app_state=app_state)
    return await result if inspect.isawaitable(result) else result

def func_app_cors_add(*, app: FastAPI, allow_origins: list = None, allow_origin_regex: str = None, allow_methods: list = None, allow_headers: list = None, expose_headers: list = None, allow_credentials: bool = False) -> None:
    """Configure CORS middleware on FastAPI application if origins are provided."""
    if not allow_origins and not allow_origin_regex: return
    app.add_middleware(CORSMiddleware, allow_origins=allow_origins or [], allow_origin_regex=allow_origin_regex, allow_methods=allow_methods or ["*"], allow_headers=allow_headers or ["*"], expose_headers=expose_headers or ["*"], allow_credentials=allow_credentials)

def func_app_gzip_add(*, app: FastAPI, minimum_size: int = 1024, compresslevel: int = 1) -> None:
    """Gzip responses over minimum_size when the client sends Accept-Encoding: gzip (browsers always do); responses already encoded (cache hits), event streams and files that are compressed already (Starlette's list: images, audio, video, zip, fonts; plus PDF and Office files) pass through. Level 1 keeps most of the size saving for a fraction of level 9's CPU."""
    already_compressed = ("application/pdf", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/vnd.openxmlformats-officedocument.presentationml.presentation")
    app.add_middleware(GZipMiddleware, minimum_size=minimum_size, compresslevel=compresslevel, exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, *already_compressed))

class _AppState(State):
    """Starlette's State with each value also kept as a plain attribute: app_state.x is a normal attribute read (about 4 times faster than State.__getattr__, and a request reads around a hundred), while _state stays the full dict that State's mapping methods and vars(app_state)["_state"] use."""
    def __setattr__(self, key: str, value: Any) -> None:
        self._state[key] = value
        object.__setattr__(self, key, value)

    def __delattr__(self, key: str) -> None:
        del self._state[key]
        object.__delattr__(self, key)

    __setitem__ = __setattr__
    __delitem__ = __delattr__

def func_app_fastapi_create(*, config_is_prod: bool = True, lifespan: Any = None, config_is_fastapi_telemetry: bool = False):
    """Create the FastAPI app; FastAPI's native OpenTelemetry stays off unless config_is_fastapi_telemetry, so requests skip its per-request provider lookup.
    app.state is _AppState: its values are plain attributes, so the reads on every request are fast.

    When on, exporters are also set up from the OTEL_* environment variables (opt-in since FastAPI 0.143)."""
    telemetry = {"auto_configure": True} if config_is_fastapi_telemetry else {"tracing": False, "metrics": False, "logs": False}
    app = FastAPI(debug=not config_is_prod, lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None, telemetry=telemetry)
    app.state = _AppState()
    return app

def func_app_atom_version_read(*, path: str = "sync.py") -> str | None:
    """Atom's version: ATOM_VERSION in the project's sync.py (the file sync updates), or None when it is missing or from before versions."""
    try: match = re.search(r'^ATOM_VERSION = "([^"]+)"$', pathlib.Path(path).read_text(), re.MULTILINE)
    except OSError: return None
    return match[1] if match else None

def func_app_structure_init(*, dir_list: tuple = ("tmp", "secret"), is_tmp_reset: bool = True) -> None:
    """Optionally reset working tmp/ directory and ensure required application directories exist."""
    if is_tmp_reset:
        if os.path.isdir("tmp") and not os.path.islink("tmp"): shutil.rmtree("tmp")
        elif os.path.exists("tmp"): os.remove("tmp")
    for d in dir_list: os.makedirs(d, exist_ok=True)

def func_app_state_add(*, app: FastAPI, data_dict: dict, prefixes: tuple) -> None:
    """Bulk register objects matching specific key prefixes onto app.state."""
    for k, v in data_dict.items():
        if k.startswith(prefixes):
            setattr(app.state, k, v)

def func_app_route_lookup_add(*, app: FastAPI) -> int:
    """Find fixed-path HTTP routes with one dict lookup instead of FastAPI checking every route in order; public FastAPI and Starlette APIs only, so a FastAPI upgrade can't silently break it.

    Only routes written the Atom way go in the table (_route_is_direct: async, request only, no dependencies, wrapped by func_app_endpoint_json_wrap, so
    calling the endpoint is all FastAPI would do), and only (method, path) pairs that the first matching route in FastAPI's own order resolves to that
    same route at startup. Anything else (static files, websockets, path parameters, dependencies, 404, 405) runs FastAPI's normal matching. Returns the number of entries.
    """
    router = app.router
    if router.middleware_stack != router.app: return 0    # router-level middleware present: keep normal matching
    routes = func_app_route_list(app=app)
    def first_match(method, path):
        scope = {"type": "http", "method": method, "path": path, "root_path": "", "app": app, "headers": [], "query_string": b""}
        return next((route for route in routes if route.matches(scope)[0] == Match.FULL), None)
    table = {}
    for route in routes:
        if not isinstance(route, APIRoute) or route.param_convertors or not _route_is_direct(route): continue
        for method in route.methods:
            key = (method, route.path)
            if key not in table and first_match(method, route.path) is route: table[key] = route
    normal_app = router.middleware_stack
    async def lookup_app(scope, receive, send):
        route = table.get((scope.get("method"), scope.get("path"))) if scope["type"] == "http" and not scope.get("root_path") else None
        if route is None: return await normal_app(scope, receive, send)
        match, child_scope = route.matches(scope)
        if match != Match.FULL: return await normal_app(scope, receive, send)
        if "router" not in scope: scope["router"] = router
        scope.update(child_scope)
        scope["route"] = route
        response = await route.endpoint(request=Request(scope, receive, send))
        return await response(scope, receive, send)
    router.middleware_stack = lookup_app
    return len(table)

def _route_is_direct(route: Any) -> bool:
    """Can lookup_app call this route without FastAPI's dependency solving? Async, only a request parameter, no dependencies (its own, its router's or the app's), and wrapped by func_app_endpoint_json_wrap so it always returns a Response."""
    endpoint = route.endpoint
    if not getattr(endpoint, "__atom_json_wrapped__", False) or not inspect.iscoroutinefunction(endpoint): return False
    if route.dependencies or route.dependant.dependencies: return False
    params = list(inspect.signature(endpoint).parameters.values())
    return len(params) == 1 and params[0].name == "request" and params[0].annotation in (Request, "Request")

async def func_app_health_ready(*, app_state: Any, timeout_sec: float = 2) -> dict:
    """Is every configured database reachable? Each pool answers a trivial query within timeout_sec, all at the same time. {"<kind>.<name>": {"is_ok", "ms"}}, names only: no host, URL or error text, since the route is public."""
    async def postgres(pool): return await pool.fetchval("SELECT 1")
    async def redis(client): return await client.ping()
    async def mssql(pool):
        async with pool.acquire() as conn, conn.cursor() as cursor: await cursor.execute("SELECT 1")
    async def clickhouse(client): return await client.query("SELECT 1")
    checks = {f"{kind}.{name}": (probe, client) for kind, probe, clients in (("postgres", postgres, app_state.client_postgres_dict), ("redis", redis, app_state.client_redis_dict), ("mssql", mssql, app_state.client_mssql_dict), ("clickhouse", clickhouse, app_state.client_clickhouse_dict)) for name, client in (clients or {}).items() if client}
    async def timed(probe, client):
        started = time.perf_counter()
        try:
            await asyncio.wait_for(probe(client), timeout=timeout_sec)
            return {"is_ok": True, "ms": round((time.perf_counter() - started) * 1000)}
        except Exception: return {"is_ok": False, "ms": round((time.perf_counter() - started) * 1000)}    # TimeoutError or a driver error: the reason stays out of a public answer
    results = await asyncio.gather(*(timed(probe, client) for probe, client in checks.values()))
    return dict(zip(checks, results, strict=True))
