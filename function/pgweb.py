# import
import asyncio
import re
from contextlib import suppress
from urllib.parse import urlsplit
import asyncpg
from starlette.datastructures import State
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse
from .api import func_api_error
from .client import func_client_postgres
from .pgweb_catalog import func_pgweb_catalog
from .pgweb_catalog import func_pgweb_detail
from .pgweb_catalog import func_pgweb_health
from .pgweb_catalog import func_pgweb_info
from .pgweb_catalog import func_pgweb_schema
from .pgweb_catalog import func_pgweb_server
from .pgweb_common import func_pgweb_dsn_safe
from .pgweb_common import func_pgweb_orjson_dumps
from .pgweb_query import PGWEB_STREAM_FORMATS
from .pgweb_query import func_pgweb_query
from .pgweb_query import func_pgweb_stream
from .pgweb_rows import func_pgweb_cell_update
from .pgweb_rows import func_pgweb_row
from .pgweb_rows import func_pgweb_row_delete
from .pgweb_rows import func_pgweb_row_insert
from .pgweb_rows import func_pgweb_rows

# function
def func_pgweb_request_check(*, request: Request, config_is_pgweb_enabled: bool) -> None:
    """Allow pgweb only when enabled, from this machine, directly (not via a proxy or tunnel) and from its own page.

    pgweb runs any SQL on any database it can reach, so each layer closes a different hole: proxies and tunnels make
    internet traffic look local, and a website open in the developer's browser can send requests to localhost.
    """
    if config_is_pgweb_enabled is not True: raise func_api_error(message="pgweb is disabled; set config_is_pgweb_enabled=true to use it locally", status_code=404)
    proxy_headers = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip", "cf-connecting-ip", "true-client-ip")
    if any(header in request.headers for header in proxy_headers): raise func_api_error(message="pgweb is not available through a proxy or tunnel", status_code=403)
    client_ip = request.client.host if request.client else None
    if client_ip not in ("127.0.0.1", "::1", "localhost", "testclient"): raise func_api_error(message="pgweb is restricted to localhost", status_code=403)
    host = re.sub(r":\d+$", "", request.headers.get("host", "").lower())    # any port
    if host not in ("localhost", "127.0.0.1", "[::1]", "testserver"): raise func_api_error(message="pgweb is restricted to localhost: open it as http://localhost:<port>/pgweb", status_code=403)    # a site whose name was rebound to 127.0.0.1 (DNS rebinding) sends its own name; testserver is the test client
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower(): raise func_api_error(message="pgweb only accepts requests from its own page", status_code=403)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json": raise func_api_error(message="pgweb requires Content-Type: application/json", status_code=415)

async def func_pgweb_connect(*, client_postgres_pgweb: dict, dsn: str = None, timeout_sec: int = 30) -> dict:
    """Create and register the pgweb connection pools: pool keeps two connections open, so a table's columns and rows are read at the same time; pool_read has every transaction read-only,
    so read-only queries and downloads need no BEGIN READ ONLY and COMMIT (two round trips less). Both pools open at the same time as the table list is read."""
    if not dsn: raise Exception("dsn is required")
    opened = await asyncio.gather(func_client_postgres(dsn=dsn, min_size=2, max_size=4), func_client_postgres(dsn=dsn, min_size=1, max_size=4, is_read_only=True), return_exceptions=True)
    async def close_opened():
        for item in opened:
            if item and not isinstance(item, BaseException):
                with suppress(Exception): await item.close()
    failed = next((item for item in opened if isinstance(item, BaseException)), None)
    if failed or not all(opened):
        await close_opened()
        raise failed or Exception("could not connect")
    pool, pool_read = opened
    cache_table = {}
    try:
        schema = await func_pgweb_schema(pool=pool, cache_table=cache_table, timeout_sec=timeout_sec)
    except Exception:
        await close_opened()
        raise
    for key in ("pool", "pool_read"):
        previous = client_postgres_pgweb.pop(key, None)
        if previous:
            with suppress(Exception): await previous.close()
    client_postgres_pgweb["pool"] = pool
    client_postgres_pgweb["pool_read"] = pool_read
    client_postgres_pgweb["dsn"] = dsn    # kept in this process only, to cancel a query when every pool connection is busy
    client_postgres_pgweb["connection_url"] = func_pgweb_dsn_safe(dsn=dsn)
    client_postgres_pgweb["cache_table"] = cache_table
    return {**schema, "connection_url": client_postgres_pgweb["connection_url"]}

async def func_pgweb_disconnect(*, client_postgres_pgweb: dict) -> dict:
    """Close and remove the pgweb connection pools."""
    pools = [client_postgres_pgweb.pop(key, None) for key in ("pool", "pool_read")]
    client_postgres_pgweb.pop("connection_url", None)
    client_postgres_pgweb.pop("dsn", None)
    client_postgres_pgweb.pop("active_queries", None)
    client_postgres_pgweb.pop("cache_table", None)
    for pool in pools:
        if pool:
            with suppress(Exception): await pool.close()
    return {}

def func_pgweb_pool(*, client_postgres_pgweb: dict, is_read_only: bool = False):
    """The pool a query or download runs on: the read-only pool in read-only mode (when there is one), else the main pool; None when not connected."""
    return (is_read_only and client_postgres_pgweb.get("pool_read")) or client_postgres_pgweb.get("pool")

async def func_pgweb(*, app_state: State, action: str, **params) -> dict:
    """Run one /pgweb action: connect, disconnect and cancel here, the others through their function (pgweb_catalog, pgweb_rows, pgweb_query) on the connection's pool."""
    client_postgres_pgweb = app_state.client_postgres_pgweb
    if action == "connect": return await func_pgweb_connect(client_postgres_pgweb=client_postgres_pgweb, **params)
    if action == "disconnect": return await func_pgweb_disconnect(client_postgres_pgweb=client_postgres_pgweb)
    pool = func_pgweb_pool(client_postgres_pgweb=client_postgres_pgweb, is_read_only=action == "query" and bool(params.get("is_read_only")))
    if not pool: raise Exception("not_connected")
    active_queries = client_postgres_pgweb.setdefault("active_queries", {})
    if action == "cancel":
        query_id = str(params.get("query_id") or "")
        backend_pid = active_queries.get(query_id)
        if not backend_pid: return {"canceled": False}
        if pool.get_idle_size() > 0: return {"canceled": bool(await pool.fetchval("SELECT pg_cancel_backend($1)", backend_pid))}
        # every pool connection is busy (the query to stop may be holding one): cancel over a connection of its own instead of waiting for one
        conn = await asyncpg.connect(client_postgres_pgweb["dsn"], timeout=10)
        try: return {"canceled": bool(await conn.fetchval("SELECT pg_cancel_backend($1)", backend_pid))}
        finally: await conn.close()
    handlers = {"schema": func_pgweb_schema, "info": func_pgweb_info, "catalog": func_pgweb_catalog, "rows": func_pgweb_rows, "row": func_pgweb_row, "query": func_pgweb_query, "detail": func_pgweb_detail,
                "health": func_pgweb_health, "server": func_pgweb_server, "update_cell": func_pgweb_cell_update, "insert_row": func_pgweb_row_insert, "delete_row": func_pgweb_row_delete}
    handler = handlers.get(action)
    if not handler: raise Exception(f"invalid action: {action}")
    if action in ("schema", "rows", "row"): params["cache_table"] = client_postgres_pgweb.setdefault("cache_table", {})
    if action == "info": params["connection_url"] = client_postgres_pgweb.get("connection_url", "—")
    if action == "query": params["active_queries"] = active_queries
    if action in ("update_cell", "insert_row"): params["client_password_hasher"] = getattr(app_state, "client_password_hasher", None)
    result = await handler(pool=pool, **params)
    if action == "schema": result["connection_url"] = client_postgres_pgweb.get("connection_url", "")    # lets a reloaded page show which server it is on
    return result

async def func_pgweb_response(*, app_state: State, ob: dict) -> Response:
    """Run a /pgweb action and build its response; errors keep their status (400 by default) and the raw Postgres message, which a SQL console needs.
    Responses are sent uncompressed (Content-Encoding: identity, which Atom's gzip passes through): pgweb answers only this machine, where gzip costs time and saves nothing (10,000 rows: 47 vs 31 ms)."""
    identity = {"Content-Encoding": "identity"}
    def error(exc: Exception) -> Response: return Response(content=func_pgweb_orjson_dumps(payload={"status": 0, "message": str(exc)}), status_code=getattr(exc, "status_code", 400), media_type="application/json", headers=identity)
    try:
        if ob.get("action") == "stream":
            pool = func_pgweb_pool(client_postgres_pgweb=app_state.client_postgres_pgweb, is_read_only=bool(ob.get("is_read_only")))
            if not pool: return error(Exception("not_connected"))
            generator = await func_pgweb_stream(pool=pool, **{key: value for key, value in ob.items() if key != "action"})
            media_type, extension = PGWEB_STREAM_FORMATS.get(ob.get("file_format") or "csv", PGWEB_STREAM_FORMATS["csv"])
            return StreamingResponse(generator, media_type=f"{media_type}; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="query-result-all.{extension}"', "Cache-Control": "no-store", **identity})
        return Response(content=func_pgweb_orjson_dumps(payload={"status": 1, "message": await func_pgweb(app_state=app_state, **ob)}), media_type="application/json", headers=identity)
    except Exception as exc:
        return error(exc)
