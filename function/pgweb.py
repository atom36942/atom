# import
import asyncio
import csv
import io
import re
import time
from contextlib import nullcontext
from contextlib import suppress
from datetime import UTC
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit
from urllib.parse import urlunsplit
import asyncpg
import orjson
from starlette.datastructures import State
from starlette.requests import Request
from starlette.responses import Response
from starlette.responses import StreamingResponse
from .clients import func_client_postgres
from .clients import func_postgres_acquire_clean
from .middleware import func_api_error
from .monitor import func_monitor_database_upgrade
from .monitor import func_monitor_wal_read
from .postgres_page import func_page_after_next
from .postgres_page import func_page_after_where
from .postgres_page import func_page_order_sql

# function
CHUNK_BYTES = 65536    # copies, dumps and CSV exports are streamed in 64 KB chunks

def func_pgweb_ident(*, parts: list) -> str:
    """Quote PostgreSQL identifiers: any name a table or column can have (capitals, spaces, hyphens, quotes), embedded quotes doubled; empty parts are skipped."""
    out = []
    for item in parts:
        if item in (None, ""): continue
        item = str(item)
        if "\x00" in item: raise Exception(f"invalid identifier: {item!r}")
        out.append('"' + item.replace('"', '""') + '"')
    return ".".join(out)

def func_pgweb_regclass(*, table: str) -> str:
    """A public table's name as regclass text, quoted, so capitals and other characters name the table exactly."""
    return func_pgweb_ident(parts=["public", table])

PGWEB_FILTER_OPS = ("=", "<>", ">", "<", ">=", "<=", "LIKE", "ILIKE", "IS NULL", "IS NOT NULL")
PGWEB_FILTER_MAX = 10    # conditions in one filter
PGWEB_PAGE_ROWS, PGWEB_PAGE_ROWS_MAX = 1000, 5000    # rows in one table page: the default and the most a page may ask for
PGWEB_RESULT_MAX_ROWS = 10000    # the query runner shows at most this many rows ...
PGWEB_RESULT_MAX_BYTES = 16 * 1024 * 1024    # ... and at most this much data (as JSON), whichever comes first; Download streams every row
PGWEB_CUT_BYTES = 16384    # a grid cell over this size comes as a preview; the page reads the whole row when it needs the real value
PGWEB_CUT_PREVIEW = 1000    # characters in a cut value's preview (the grid shows 500)

def func_pgweb_cut_kind(*, column_type: str) -> str:
    """How a column's size is measured without reading the value: octet_length for text types (the stored size), pg_column_size for json, jsonb and xml; '' for columns never cut."""
    column_type = str(column_type or "").lower()
    if column_type == "text" or column_type.startswith("character varying"): return "octet_length"
    if column_type in ("json", "jsonb", "xml"): return "pg_column_size"
    return ""

def func_pgweb_cut_python(*, rows: list) -> list:
    """Cut long values of rows already read (a first page read before the table's column types are known); returns [[row, column], ...] of the cells now holding a preview."""
    cut = []
    for row_index, row in enumerate(rows):
        for column_index, value in enumerate(row):
            if isinstance(value, str): text = value
            elif isinstance(value, (dict, list)): text = orjson.dumps(value, default=lambda value: func_pgweb_jsonable(value=value)).decode()
            else: continue
            if len(text) > PGWEB_CUT_BYTES // 4 and len(text.encode()) > PGWEB_CUT_BYTES:
                row[column_index] = text[:PGWEB_CUT_PREVIEW]
                cut.append([row_index, column_index])
    return cut

def func_pgweb_jsonable(*, value: Any) -> Any:
    """Convert PostgreSQL values unsupported by the JSON encoder; numeric (Decimal, the commonest) is checked first."""
    if type(value) is Decimal: return str(value)
    if value is None or isinstance(value, (bool, float, str)): return value
    if isinstance(value, int): return value if abs(value) <= 9007199254740991 else str(value)
    if isinstance(value, (bytes, bytearray, memoryview)): return "\\x" + bytes(value).hex()
    if isinstance(value, dict): return {str(key): func_pgweb_jsonable(value=item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)): return [func_pgweb_jsonable(value=item) for item in value]
    if hasattr(value, "isoformat"):
        try: return value.isoformat()
        except (TypeError, ValueError): pass
    return str(value)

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
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower(): raise func_api_error(message="pgweb only accepts requests from its own page", status_code=403)
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json": raise func_api_error(message="pgweb requires Content-Type: application/json", status_code=415)
    return

def func_pgweb_orjson_dumps(*, payload: dict) -> bytes:
    """Fast C/Rust JSON serialization with automatic fallback for PostgreSQL data types."""
    return orjson.dumps(payload, default=lambda value: func_pgweb_jsonable(value=value))

def func_pgweb_pack(*, records: Any) -> dict:
    """Pack asyncpg records for the browser grid with zero-copy row packing."""
    if not records: return {"cols": [], "rows": []}
    cols = [str(k) for k in records[0].keys()]
    return {"cols": cols, "rows": [list(r.values()) for r in records]}

def func_pgweb_dsn_safe(*, dsn: str) -> str:
    """Return connection context without exposing the password."""
    try:
        parsed = urlsplit(dsn)
        if not parsed.scheme: return dsn
        auth = parsed.username or ""
        if parsed.password is not None: auth += ":***"
        if auth: auth += "@"
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["): host = f"[{host}]"
        port = f":{parsed.port}" if parsed.port else ""
        return urlunsplit((parsed.scheme, f"{auth}{host}{port}", parsed.path, parsed.query, parsed.fragment))
    except Exception: return "connection URL unavailable"

def func_pgweb_write_check(*, sql: str, is_confirmed: bool = False, is_read_only: bool = False) -> None:
    """Refuse empty SQL, and DROP, TRUNCATE or UPDATE/DELETE without WHERE unless confirmed (read-only mode cannot write anyway).
    Each statement of a script is checked, comments removed; EXPLAIN ANALYZE runs its statement, and a WITH can hide an UPDATE or DELETE, so both count."""
    if not sql or not sql.strip(): raise Exception("sql is required")
    if is_read_only or is_confirmed: return
    text = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S).lower()
    for part in text.split(";"):
        statement = " ".join(part.split())
        statement = re.sub(r"^explain\s+(\([^)]*analyze[^)]*\)|analyze)\s*(verbose\s+)?", "", statement)    # EXPLAIN ANALYZE executes what follows
        writes = statement.startswith(("update ", "delete ")) or (statement.startswith("with ") and re.search(r"\b(update|delete)\b", statement))
        if statement.startswith(("truncate", "drop ")) or (writes and " where " not in statement): raise Exception("unbounded_write")

def func_pgweb_select_body(*, sql: str) -> str | None:
    """The SQL without trailing semicolons when it reads rows (SELECT, WITH, VALUES, TABLE, or one in parentheses), so it can run inside SELECT * FROM (...) or COPY (...); None for anything else."""
    body = str(sql or "").strip()
    while body.endswith(";"): body = body[:-1].rstrip()
    lead = re.sub(r"^(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/|\()*", "", body, flags=re.S)
    return body if re.match(r"(select|with|values|table)\b", lead[:8], re.I) else None

PGWEB_WRAP_ERRORS = (asyncpg.PostgresSyntaxError, asyncpg.FeatureNotSupportedError)    # SQL that reads rows but cannot be wrapped (SELECT INTO, a WITH that writes, a script): it runs as typed instead

async def func_pgweb_column_type(*, pool: asyncpg.Pool, table: str, column: str, timeout_sec: int = 30) -> str:
    """Full type of a public table's column (e.g. numeric(10,2)), or None when the column does not exist."""
    return await pool.fetchval("SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid = $1::regclass AND attname = $2 AND attnum > 0 AND NOT attisdropped", func_pgweb_regclass(table=table), column, timeout=timeout_sec)

def func_pgweb_latest_first(*, pk: str, pk_type: str) -> bool:
    """A table keyed by an integer id opens newest first."""
    return bool(pk == "id" and any(kind in str(pk_type or "").lower() for kind in ("smallint", "integer", "bigint", "smallserial", "serial", "bigserial")))

async def func_pgweb_schema(*, pool: asyncpg.Pool, cache_table: dict = None, timeout_sec: int = 30) -> dict:
    """Database name, server version and the public tree (non-extension tables, views, materialized views) in one query; each table's single-column primary key goes into cache_table, so opening it reads its rows and columns at the same time."""
    records = await pool.fetch("""
        SELECT current_database() AS database, version() AS version, t.*
        FROM (SELECT 1) one LEFT JOIN (
          SELECT n.nspname AS schema_name, c.relname AS name,
                 CASE
                   WHEN c.relkind IN ('r','p') THEN 'table'
                   WHEN c.relkind = 'v' THEN 'view'
                   WHEN c.relkind = 'm' THEN 'materialized_view'
                 END AS kind,
                 k.attname AS pk, format_type(k.atttypid, k.atttypmod) AS pk_type
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
          LEFT JOIN LATERAL (SELECT a.attname, a.atttypid, a.atttypmod FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                             WHERE i.indrelid = c.oid AND i.indisprimary AND i.indnkeyatts = 1) k ON true
          WHERE c.relkind IN ('r','p','v','m') AND n.nspname = 'public' AND NOT c.relispartition
            AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype = 'e')
        ) t ON true
        ORDER BY t.schema_name, t.name""", timeout=timeout_sec)
    tree, keys = {}, {}
    for row in records:
        if row["name"] is None: continue    # no tables: the one row only carries the database name
        tree.setdefault(row["schema_name"], {}).setdefault(row["kind"], []).append({"name": row["name"]})
        keys[row["name"]] = {"pk": row["pk"], "latest_first": func_pgweb_latest_first(pk=row["pk"], pk_type=row["pk_type"])}
    if cache_table is not None:
        cache_table.clear()
        cache_table.update(keys)
    return {"tree": tree, "database": records[0]["database"], "version": records[0]["version"].split(" on ")[0]}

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

async def func_pgweb_info(*, pool: asyncpg.Pool, connection_url: str, timeout_sec: int = 30) -> dict:
    """Return database properties plus user-owned and extension-owned public object counts and sizes, in one round trip."""
    row = await pool.fetchrow("""
        WITH ext AS (SELECT classid, objid FROM pg_depend WHERE deptype = 'e'),
        rel AS (SELECT c.oid, c.relkind, c.relispartition, (c.oid, 'pg_class'::regclass) IN (SELECT objid, classid FROM ext) AS is_ext
                FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public'),
        routine AS (SELECT p.prokind, (p.oid, 'pg_proc'::regclass) IN (SELECT objid, classid FROM ext) AS is_ext
                    FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public'),
        user_table AS (SELECT oid FROM rel WHERE relkind IN ('r','p') AND NOT relispartition AND NOT is_ext)
        SELECT current_database() AS database, current_user AS user_name, current_setting('server_version') AS version,
               pg_database_size(current_database()) AS database_size_bytes,
               pg_encoding_to_char(d.encoding) AS encoding, d.datcollate AS collation, current_setting('TimeZone') AS time_zone,
               (SELECT count(*) FROM user_table) AS tables,
               (SELECT count(*) FROM rel WHERE relkind = 'v' AND NOT is_ext) AS views,
               (SELECT count(*) FROM rel WHERE relkind = 'm' AND NOT is_ext) AS materialized_views,
               (SELECT count(*) FROM rel WHERE relkind IN ('i','I') AND NOT is_ext) AS indexes,
               (SELECT coalesce(sum(pg_table_size(oid)), 0) FROM user_table) AS tables_size_bytes,
               (SELECT coalesce(sum(pg_table_size(oid)), 0) FROM rel WHERE relkind = 'm' AND NOT is_ext) AS materialized_views_size_bytes,
               (SELECT coalesce(sum(pg_relation_size(oid)), 0) FROM rel WHERE relkind = 'i' AND NOT is_ext) AS indexes_size_bytes,
               (SELECT coalesce(sum(pg_relation_size(oid)), 0) FROM rel WHERE relkind = 'S' AND NOT is_ext) AS sequences_size_bytes,
               (SELECT count(*) FROM rel WHERE relkind = 'S' AND NOT is_ext) AS sequences,
               (SELECT count(*) FROM routine WHERE prokind IN ('f','w') AND NOT is_ext) AS functions,
               (SELECT count(*) FROM routine WHERE prokind = 'p' AND NOT is_ext) AS procedures,
               (SELECT count(*) FROM pg_attribute a JOIN user_table t ON t.oid = a.attrelid WHERE a.attnum > 0 AND NOT a.attisdropped) AS columns,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid) AS constraints,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid WHERE c.contype = 'p') AS primary_keys,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid WHERE c.contype = 'f') AS foreign_keys,
               (SELECT count(*) FROM pg_constraint c JOIN user_table t ON t.oid = c.conrelid WHERE c.contype = 'u') AS unique_constraints,
               (SELECT count(*) FROM pg_policy p JOIN user_table t ON t.oid = p.polrelid) AS policies,
               (SELECT count(*) FROM pg_trigger t JOIN rel r ON r.oid = t.tgrelid
                WHERE NOT t.tgisinternal AND NOT r.is_ext AND (t.oid, 'pg_trigger'::regclass) NOT IN (SELECT objid, classid FROM ext)) AS triggers,
               (SELECT count(*) FROM pg_trigger t JOIN rel r ON r.oid = t.tgrelid WHERE t.tgisinternal) AS internal_triggers,
               (SELECT count(*) FROM pg_extension) AS extension_count,
               (SELECT count(*) FROM rel WHERE is_ext) AS extension_relations,
               (SELECT count(*) FROM routine WHERE is_ext) AS extension_routines
        FROM pg_database d WHERE d.datname = current_database()""", timeout=timeout_sec)
    return {**{key: func_pgweb_jsonable(value=value) for key, value in row.items()}, "connection_url": connection_url, "schema_scope": "public"}

async def func_pgweb_catalog(*, pool: asyncpg.Pool, kind: str, timeout_sec: int = 30) -> dict:
    """Return one lazily requested public-schema catalog; its columns come from the query itself."""
    relation_kinds = {"tables": ("'r','p'", "Table"), "views": ("'v'", "View"), "materialized_views": ("'m'", "Materialized view")}
    if kind in relation_kinds:
        relkinds, label = relation_kinds[kind]
        table_counts = """(SELECT count(*) FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped) AS columns,
                   (SELECT count(*) FROM pg_index i WHERE i.indrelid=c.oid) AS indexes,
                   (SELECT count(*) FROM pg_constraint con WHERE con.conrelid=c.oid) AS constraints,
                   (SELECT count(*) FROM pg_trigger t WHERE t.tgrelid=c.oid AND NOT t.tgisinternal) AS triggers,
                   (SELECT count(*) FROM pg_policy p WHERE p.polrelid=c.oid) AS policies,""" if kind == "tables" else ""
        query = f"""
            SELECT n.nspname AS schema, c.relname AS name, $1::text AS type, pg_get_userbyid(c.relowner) AS owner, {table_counts}
                   CASE WHEN c.relkind IN ('r','p','m') THEN to_char((pg_total_relation_size(c.oid))/1048576.0, CASE WHEN (pg_total_relation_size(c.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' ELSE '—' END AS size,
                   c.reltuples::bigint AS estimated_rows
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind IN ({relkinds}) AND NOT c.relispartition
              AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY c.relname"""  # noqa: S608 - fixed relkind values and column list only
        args = (label,)
    elif kind == "columns":
        query, args = """
            SELECT n.nspname AS schema, c.relname AS table_name, a.attnum AS position, a.attname AS name,
                   format_type(a.atttypid,a.atttypmod) AS type, NOT a.attnotnull AS nullable,
                   pg_get_expr(ad.adbin,ad.adrelid) AS default_value,
                   CASE a.attidentity WHEN 'a' THEN 'Identity always' WHEN 'd' THEN 'Identity by default'
                     ELSE CASE WHEN a.attgenerated<>'' THEN pg_get_expr(ad.adbin,ad.adrelid) END END AS generated
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            LEFT JOIN pg_attrdef ad ON ad.adrelid=a.attrelid AND ad.adnum=a.attnum
            WHERE n.nspname='public' AND c.relkind IN ('r','p') AND NOT c.relispartition
              AND a.attnum>0 AND NOT a.attisdropped
              AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY c.relname,a.attnum""", ()
    elif kind == "indexes":
        query, args = """
            SELECT n.nspname AS schema, i.relname AS name, t.relname AS table_name,
                   am.amname AS method, x.indisunique AS unique, x.indisprimary AS primary,
                   to_char((pg_relation_size(i.oid))/1048576.0, CASE WHEN (pg_relation_size(i.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS size, pg_get_indexdef(i.oid) AS definition
            FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid JOIN pg_class t ON t.oid=x.indrelid
            JOIN pg_namespace n ON n.oid=i.relnamespace JOIN pg_am am ON am.oid=i.relam
            WHERE n.nspname='public' AND (i.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e') ORDER BY i.relname""", ()
    elif kind in ("constraints", "primary_keys", "foreign_keys", "unique_constraints"):
        constraint_type = {"constraints": None, "primary_keys": "p", "foreign_keys": "f", "unique_constraints": "u"}[kind]
        query, args = """
            SELECT n.nspname AS schema, c.relname AS table_name, con.conname AS name,
                   CASE con.contype WHEN 'p' THEN 'Primary key' WHEN 'f' THEN 'Foreign key'
                     WHEN 'u' THEN 'Unique' WHEN 'c' THEN 'Check' WHEN 'x' THEN 'Exclusion'
                     ELSE con.contype::text END AS type,
                   COALESCE((SELECT string_agg(a.attname, ', ' ORDER BY k.ord)
                     FROM unnest(con.conkey) WITH ORDINALITY k(attnum,ord)
                     JOIN pg_attribute a ON a.attrelid=con.conrelid AND a.attnum=k.attnum),'') AS columns,
                   CASE WHEN con.confrelid<>0 THEN con.confrelid::regclass::text END AS "references",
                   con.convalidated AS validated, pg_get_constraintdef(con.oid,true) AS definition
            FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND ($1::text IS NULL OR con.contype::text=$1)
              AND (c.oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY c.relname,con.conname""", (constraint_type,)
    elif kind == "policies":
        query, args = """
            SELECT schemaname AS schema, tablename AS table_name, policyname AS name,
                   CASE WHEN permissive='PERMISSIVE' THEN 'Permissive' ELSE 'Restrictive' END AS mode,
                   cmd AS command, COALESCE(array_to_string(roles,', '),'') AS roles,
                   qual AS using_expression, with_check AS check_expression
            FROM pg_policies p WHERE p.schemaname='public'
              AND (format('%I.%I',p.schemaname,p.tablename)::regclass::oid, 'pg_class'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY tablename,policyname""", ()
    elif kind == "sequences":
        query, args = """
            SELECT schemaname AS schema, sequencename AS name, sequenceowner AS owner, data_type,
                   start_value, min_value, max_value, increment_by, cycle
            FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename""", ()
    elif kind in ("functions", "procedures"):
        prokind = "p" if kind == "procedures" else "fw"
        query, args = """
            SELECT n.nspname AS schema, p.proname AS name, pg_get_userbyid(p.proowner) AS owner,
                   CASE p.prokind WHEN 'p' THEN 'Procedure' WHEN 'w' THEN 'Window function' ELSE 'Function' END AS type,
                   pg_get_function_identity_arguments(p.oid) AS arguments,
                   pg_get_function_result(p.oid) AS result, l.lanname AS language,
                   pg_get_functiondef(p.oid) AS definition
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang
            WHERE n.nspname='public' AND p.prokind::text = ANY($1::text[])
              AND (p.oid, 'pg_proc'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e')
            ORDER BY p.proname, pg_get_function_identity_arguments(p.oid)""", (list(prokind),)
    elif kind in ("triggers", "internal_triggers"):
        internal = kind == "internal_triggers"
        query, args = """
            SELECT n.nspname AS schema, c.relname AS table_name, t.tgname AS name,
                   CASE t.tgenabled WHEN 'D' THEN 'Disabled' WHEN 'R' THEN 'Replica' WHEN 'A' THEN 'Always' ELSE 'Enabled' END AS enabled,
                   p.proname AS function, pg_get_triggerdef(t.oid) AS definition
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_proc p ON p.oid=t.tgfoid WHERE n.nspname='public' AND t.tgisinternal=$1
              AND ($1 OR (t.oid, 'pg_trigger'::regclass) NOT IN (SELECT objid, classid FROM pg_depend WHERE deptype='e'))
            ORDER BY c.relname,t.tgname""", (internal,)
    elif kind == "extensions":
        query, args = """
            SELECT e.extname AS name, e.extversion AS version, n.nspname AS schema,
                   pg_get_userbyid(e.extowner) AS owner, obj_description(e.oid,'pg_extension') AS description
            FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace ORDER BY e.extname""", ()
    elif kind == "extension_relations":
        query, args = """
            SELECT e.extname AS extension, n.nspname AS schema, c.relname AS name,
                   CASE c.relkind WHEN 'r' THEN 'Table' WHEN 'p' THEN 'Partitioned table' WHEN 'v' THEN 'View'
                     WHEN 'm' THEN 'Materialized view' WHEN 'i' THEN 'Index' WHEN 'S' THEN 'Sequence' ELSE c.relkind::text END AS type
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_depend d ON d.objid=c.oid AND d.classid='pg_class'::regclass AND d.deptype='e'
            JOIN pg_extension e ON e.oid=d.refobjid WHERE n.nspname='public' ORDER BY e.extname,c.relname""", ()
    elif kind == "extension_routines":
        query, args = """
            SELECT e.extname AS extension, n.nspname AS schema, p.proname AS name,
                   CASE p.prokind WHEN 'p' THEN 'Procedure' WHEN 'w' THEN 'Window function' ELSE 'Function' END AS type,
                   pg_get_function_identity_arguments(p.oid) AS arguments, l.lanname AS language
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace JOIN pg_language l ON l.oid=p.prolang
            JOIN pg_depend d ON d.objid=p.oid AND d.classid='pg_proc'::regclass AND d.deptype='e'
            JOIN pg_extension e ON e.oid=d.refobjid WHERE n.nspname='public' ORDER BY e.extname,p.proname""", ()
    else:
        raise Exception(f"invalid catalog: {kind}")
    async with pool.acquire() as conn:
        statement = await conn.prepare(query, timeout=timeout_sec)
        columns, records = [attribute.name for attribute in statement.get_attributes()], await statement.fetch(*args, timeout=timeout_sec)
    return {"columns": columns, "rows": [{key: func_pgweb_jsonable(value=value) for key, value in record.items()} for record in records]}

async def func_pgweb_rows(*, pool: asyncpg.Pool, table: str, limit: int = PGWEB_PAGE_ROWS, after: Any = None,
                          filters: list = None, filter_join: str = "and", is_desc: bool = False, pk: str = None, is_meta: bool = False,
                          cache_table: dict = None, timeout_sec: int = 30) -> dict:
    """Read one public table page and optional grid metadata: {"cols", "rows", "after", "ms"[, "meta"]}, ordered by the single-column primary key (is_desc: newest first)
    and paged after the cursor with Atom's func_page_* helpers (after: the previous page's after, None on the last page), never OFFSET. cache_table (one per pgweb connection) keeps each table's key and column types: opening a table reads its columns and rows at the same time, and later pages and filters skip the type lookup.
    filters: up to PGWEB_FILTER_MAX conditions [{"col", "op", "value"}], all of them (filter_join "and") or any of them ("or"); each column must be the table's, each operator one of PGWEB_FILTER_OPS, and every value goes as a parameter."""
    if not table: raise Exception("table is required")
    limit = max(1, min(int(limit or PGWEB_PAGE_ROWS), PGWEB_PAGE_ROWS_MAX))
    cache_table = {} if cache_table is None else cache_table
    async def column_type(column):
        return (cache_table.get(table) or {}).get("types", {}).get(column) or await func_pgweb_column_type(pool=pool, table=table, column=column, timeout_sec=timeout_sec)
    async def page(pk, is_desc):
        args, clauses, keys = [], [], []
        if pk:
            pk_type = await column_type(pk)
            if not pk_type: raise Exception(f"unknown primary key column: {pk}")
            keys = [{"name": pk, "sql": func_pgweb_ident(parts=[pk]), "desc": bool(is_desc), "type": pk_type, "nullable": False}]
        if after not in (None, ""):
            if not keys: raise Exception("paging needs a single-column primary key")
            clauses.append(func_page_after_where(keys=keys, after=after, values=args))
        if filters:
            if not isinstance(filters, list) or len(filters) > PGWEB_FILTER_MAX: raise Exception(f"filters: a list of at most {PGWEB_FILTER_MAX} conditions")
            join = str(filter_join or "and").lower()
            if join not in ("and", "or"): raise Exception("filter_join must be and or or")
            conditions = []
            for item in filters:
                item = item if isinstance(item, dict) else {}
                column, operator, value = item.get("col"), str(item.get("op") or "=").upper(), item.get("value")
                if operator not in PGWEB_FILTER_OPS: raise Exception("invalid filter operator")
                filter_type = await column_type(column) if column else None
                if not filter_type: raise Exception(f"unknown filter column: {column}")
                column_sql = func_pgweb_ident(parts=[column])
                if operator.startswith("IS "):
                    conditions.append(f"{column_sql} {operator}")
                    continue
                args.append("" if value is None else str(value))
                if operator.endswith("LIKE"): conditions.append(f"{column_sql}{'' if re.fullmatch(r'(text|citext|character( varying)?)(\(\d+\))?', filter_type) else '::text'} {operator} ${len(args)}::text")    # any column type compares as text (uuid, json, arrays, enums, dates)
                else: conditions.append(f"{column_sql} {operator} (${len(args)}::text)::{filter_type}")
            clauses.append("(" + f" {join.upper()} ".join(conditions) + ")")
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        order_sql = f" ORDER BY {func_page_order_sql(keys=keys)}" if keys else ""
        # a table with a key: values over PGWEB_CUT_BYTES come as a preview, measured in SQL without reading them, so a page of large json or text stays small
        # (the page reads the whole row by its key when it needs it); before the column types are known, the values are cut after reading
        types = (cache_table.get(table) or {}).get("types") if keys else None
        cuttable = [(index, name, func_pgweb_cut_kind(column_type=kind)) for index, (name, kind) in enumerate(types.items()) if name != pk and func_pgweb_cut_kind(column_type=kind)] if types else []
        select_sql = "*"
        if cuttable:
            cut_sql = {name: (f"{measure}({func_pgweb_ident(parts=[name])}) > {PGWEB_CUT_BYTES}", func_pgweb_ident(parts=[name])) for _, name, measure in cuttable}
            select_sql = ", ".join(f"CASE WHEN {cut_sql[name][0]} THEN NULL ELSE {cut_sql[name][1]} END AS {cut_sql[name][1]}" if name in cut_sql else func_pgweb_ident(parts=[name]) for name in types)
            select_sql += "".join(f", CASE WHEN {cut_sql[name][0]} THEN left({cut_sql[name][1]}::text, {PGWEB_CUT_PREVIEW}) END AS \"__pgweb_cut_{index}\"" for index, name, _ in cuttable)
        started = time.perf_counter()
        sql_from = f" FROM {func_pgweb_ident(parts=["public", table])}{where_sql}{order_sql} LIMIT {limit + 1}"
        try: records = await pool.fetch(f"SELECT {select_sql}{sql_from}", *args, timeout=timeout_sec)    # identifiers via func_pgweb_ident, sizes and limit are integers
        except asyncpg.UndefinedColumnError:
            if select_sql == "*": raise
            cache_table.get(table, {}).pop("types", None)    # a column changed since the types were read: read every column and cut after reading
            cuttable, select_sql = [], "*"
            records = await pool.fetch(f"SELECT *{sql_from}", *args, timeout=timeout_sec)
        if cuttable:
            names = list(types)
            out = {"cols": names, "rows": [[record[index] for index in range(len(names))] for record in records[:limit]]}
            cut = []
            for row_index, (record, row) in enumerate(zip(records[:limit], out["rows"], strict=True)):
                for index, _, _ in cuttable:
                    preview = record[f"__pgweb_cut_{index}"]
                    if preview is not None: row[index] = preview; cut.append([row_index, index])
        else:
            out = func_pgweb_pack(records=records[:limit])
            cut = func_pgweb_cut_python(rows=out["rows"]) if keys else []
        if cut: out["cut"] = cut
        out["after"] = func_page_after_next(keys=keys, rows=records, limit=limit) if keys else None
        out["ms"] = round((time.perf_counter() - started) * 1000, 1)    # the page query alone, so the page can explain a slow filter
        return out
    if not is_meta: return await page(pk, is_desc)
    def plan(key):
        """The key and direction of the first page: a table keyed by an integer id opens newest first."""
        return (pk or key["pk"], True if key["latest_first"] and not pk else is_desc)
    async def read_catalog():
        return await pool.fetch("""
            SELECT a.attnum AS position, a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type,
                   NOT a.attnotnull AS nullable,
                   pg_get_expr(d.adbin, d.adrelid) AS default_value,
                   (SELECT string_agg(k.label, ', ' ORDER BY k.rank)
                    FROM (SELECT DISTINCT
                                 CASE con.contype WHEN 'p' THEN 'Primary' WHEN 'f' THEN 'Foreign' WHEN 'u' THEN 'Unique' END AS label,
                                 CASE con.contype WHEN 'p' THEN 1 WHEN 'f' THEN 2 WHEN 'u' THEN 3 END AS rank
                          FROM pg_constraint con
                          WHERE con.conrelid = c.oid AND a.attnum = ANY(con.conkey) AND con.contype IN ('p','f','u')) k) AS key_type,
                   CASE a.attidentity WHEN 'a' THEN 'Identity always' WHEN 'd' THEN 'Identity by default'
                     ELSE CASE WHEN a.attgenerated <> '' THEN pg_get_expr(d.adbin, d.adrelid) END END AS generated,
                   (SELECT pa.attname FROM pg_index i JOIN pg_attribute pa ON pa.attrelid = i.indrelid AND pa.attnum = ANY(i.indkey)
                    WHERE i.indrelid = a.attrelid AND i.indisprimary AND i.indnkeyatts = 1
                    ORDER BY array_position(i.indkey::smallint[], pa.attnum) LIMIT 1) AS pk,
                   to_char((c.relpages::bigint * 8192)/1048576.0, CASE WHEN (c.relpages::bigint * 8192) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS total_size, c.reltuples::bigint AS estimated_rows,
                   (SELECT array_agg(t.tgname::text ORDER BY t.tgname) FROM pg_trigger t
                    WHERE t.tgrelid = c.oid AND NOT t.tgisinternal AND t.tgenabled <> 'D' AND (t.tgtype & 4) <> 0) AS insert_triggers
            FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = $1::regclass AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""", func_pgweb_regclass(table=table), timeout=timeout_sec)
    known = cache_table.get(table)
    guess = plan(known) if known else None
    if guess:
        catalog, out = await asyncio.gather(read_catalog(), page(*guess), return_exceptions=True)
        if isinstance(catalog, BaseException): raise catalog
    else:
        catalog, out = await read_catalog(), None
    first_meta = catalog[0] if catalog else None
    detected_pk = first_meta["pk"] if first_meta else None
    pk_type = next((row["type"] for row in catalog if row["name"] == detected_pk), "")
    meta = {"columns": [{k: row[k] for k in ("position", "name", "type", "key_type", "nullable", "default_value", "generated")} for row in catalog],
            "pk": detected_pk, "latest_first": func_pgweb_latest_first(pk=detected_pk, pk_type=pk_type),
            "stats": {"total_size": first_meta["total_size"] if first_meta else "0 bytes",
                      "estimated_rows": first_meta["estimated_rows"] if first_meta and first_meta["estimated_rows"] >= 0 else None},    # PostgreSQL's estimate (pg_class.reltuples, kept by VACUUM and ANALYZE): instant at any size; None before the table was first analyzed
            "insert_triggers": list(first_meta["insert_triggers"] or []) if first_meta else []}
    cache_table[table] = {"pk": meta["pk"], "latest_first": meta["latest_first"], "types": {row["name"]: row["type"] for row in catalog}}
    if plan(meta) != guess or isinstance(out, BaseException): out = await page(*plan(meta))    # the remembered key was out of date: read the page again with the real one
    out["meta"] = meta
    return out

async def func_pgweb_row(*, pool: asyncpg.Pool, table: str, pk: str, pk_value: Any, cache_table: dict = None, timeout_sec: int = 30) -> dict:
    """One whole row of a public table, found by its single-column primary key: the grid's row when some of its values came as a preview."""
    if not table or not pk: raise Exception("table and pk are required")
    if isinstance(pk_value, bool) or pk_value in (None, ""): raise Exception("primary key value is required")
    pk_type = ((cache_table or {}).get(table) or {}).get("types", {}).get(pk) or await func_pgweb_column_type(pool=pool, table=table, column=pk, timeout_sec=timeout_sec)
    if not pk_type: raise Exception(f"unknown primary key column: {pk}")
    records = await pool.fetch(f"SELECT * FROM {func_pgweb_ident(parts=['public', table])} WHERE {func_pgweb_ident(parts=[pk])} = ($1::text)::{pk_type}", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, type from pg_catalog
    return func_pgweb_pack(records=records)

async def func_pgweb_query(*, pool: asyncpg.Pool, sql: str, is_confirmed: bool = False, is_read_only: bool = False, is_explain: bool = False,
                           query_id: str = None, active_queries: dict = None, timeout_sec: int = 30) -> dict:
    """Execute query-runner SQL with write guards and optional read-only mode. is_explain: the page's Explain, which must stay one statement
    (a script would run its other statements, which Explain promises not to).
    SQL that reads rows runs as SELECT * FROM (<sql>) LIMIT 10001 in one cached statement: no cursor, so PostgreSQL may use parallel workers (it never does for a cursor:
    count(*) of 1M rows 17 vs 37 ms), no transaction, and a query run again takes one round trip. Read-only mode on the read-only pool (pool.atom_read_only) needs no transaction either;
    on another pool it runs in a read-only transaction. Other SQL (writes, DDL, scripts, EXPLAIN, SHOW) is prepared and run as typed.
    Rows come back up to PGWEB_RESULT_MAX_ROWS and PGWEB_RESULT_MAX_BYTES, so a result never outgrows the browser: {"truncated": True, "limit": "rows" or "size"} says it was cut."""
    func_pgweb_write_check(sql=sql, is_confirmed=is_confirmed, is_read_only=is_read_only)
    result_limit = PGWEB_RESULT_MAX_ROWS
    body = None if is_explain else func_pgweb_select_body(sql=sql)
    read_only_tx = bool(is_read_only) and not getattr(pool, "atom_read_only", False)
    def rows(records):
        out = func_pgweb_pack(records=records[:result_limit])
        out["truncated"], out["limit"] = len(records) > result_limit, "rows" if len(records) > result_limit else None
        size = 0
        for index, row in enumerate(out["rows"]):    # a page the browser can hold: big values could make 10,000 rows hundreds of MB
            size += len(func_pgweb_orjson_dumps(payload=row))
            if size > PGWEB_RESULT_MAX_BYTES:
                out["rows"] = out["rows"][:index]
                out["truncated"], out["limit"] = True, "size"
                break
        return out
    async with func_postgres_acquire_clean(client_postgres=pool) as conn:
        backend_pid = conn.get_server_pid()    # known since the connection opened: no round trip
        if query_id and active_queries is not None: active_queries[query_id] = backend_pid
        try:
            if body is not None:
                try:
                    async with conn.transaction(readonly=True) if read_only_tx else nullcontext():
                        return rows(await conn.fetch(f"SELECT * FROM ({body}\n) AS pgweb_query LIMIT {result_limit + 1}", timeout=timeout_sec))  # noqa: S608 - SQL console by design
                except PGWEB_WRAP_ERRORS: pass
            # prepared outside any transaction (preparing runs nothing), so a script of several statements needs no savepoint to try it
            try: statement = await conn.prepare(sql, timeout=timeout_sec)
            except Exception as exc:
                if "multiple commands" not in str(exc).lower(): raise
                if is_explain: raise Exception("Explain takes one statement; run the script with Execute") from exc
                statement = None
            is_cursor = statement is not None and bool(statement.get_attributes())
            async with conn.transaction(readonly=bool(is_read_only)) if read_only_tx or is_cursor else nullcontext():    # a cursor needs a transaction; a script is one transaction anyway
                if statement is None:
                    status = await conn.execute(sql, timeout=timeout_sec)
                    return {"cols": ["status"], "rows": [[status]], "truncated": False}
                if not is_cursor:    # a write without RETURNING, DDL: its status (e.g. UPDATE 500), not "0 rows"
                    await statement.fetch(timeout=timeout_sec)
                    return {"cols": ["status"], "rows": [[statement.get_statusmsg()]], "truncated": False}
                cursor = await statement.cursor(timeout=timeout_sec)    # INSERT ... RETURNING, EXPLAIN, SHOW: read only the rows shown
                return rows(await cursor.fetch(result_limit + 1))
        finally:
            if query_id and active_queries is not None and active_queries.get(query_id) == backend_pid:
                active_queries.pop(query_id, None)

async def func_pgweb_copy_chunks(*, conn, body: str, timeout_sec: int, chunk_bytes: int = CHUNK_BYTES, copy_format: str = "csv"):
    """PostgreSQL's own output of a query that reads rows (COPY (<body>) TO STDOUT, CSV with a header or COPY's text format), in chunks of about chunk_bytes;
    the server writes it in C, while a bounded queue keeps a slow download from buffering the result."""
    queue = asyncio.Queue(maxsize=16)
    buffer = bytearray()
    async def sink(data):
        buffer.extend(data)
        if len(buffer) >= chunk_bytes:
            await queue.put(bytes(buffer))
            buffer.clear()
    async def run():
        try:
            await conn.copy_from_query(f"{body}\n", output=sink, format=copy_format, header=True if copy_format == "csv" else None, timeout=timeout_sec)
            if buffer: await queue.put(bytes(buffer))
            await queue.put(None)
        except Exception as exc: await queue.put(exc)
    task = asyncio.create_task(run())
    try:
        while (item := await queue.get()) is not None:
            if isinstance(item, Exception): raise item
            yield item
    finally:
        task.cancel()
        with suppress(BaseException): await task

PGWEB_STREAM_FORMATS = {"csv": ("text/csv", "csv"), "copy": ("application/sql", "sql"), "insert": ("application/sql", "sql"), "jsonl": ("application/x-ndjson", "jsonl")}
PGWEB_INSERT_ROWS = 500
PGWEB_DUMP_TYPE_SQL = """SELECT CASE o WHEN 1042 THEN 'bpchar' WHEN 1014 THEN 'bpchar[]' WHEN 1560 THEN 'bit varying' WHEN 1561 THEN 'bit varying[]' WHEN 705 THEN 'text' WHEN 2249 THEN 'text'
    ELSE format_type(o, NULL) END FROM unnest($1::oid[]) WITH ORDINALITY AS u(o, n) ORDER BY n"""    # no length on char(n) / bit(n) means 1: unbounded instead; unknown and record as text

def func_pgweb_dump_target(*, table_name: str) -> str:
    """The table a SQL dump loads into, quoted: schema.table when typed so (plain names on both sides), else one name; query_result when empty."""
    name = str(table_name or "").strip() or "query_result"
    match = re.fullmatch(r"([A-Za-z_]\w*)\.([A-Za-z_]\w*)", name)
    return func_pgweb_ident(parts=list(match.groups())) if match else func_pgweb_ident(parts=[name])

async def func_pgweb_dump_chunks(*, conn, body: str, file_format: str, table_name: str = None, is_create: bool = True, timeout_sec: int = 300, chunk_bytes: int = CHUNK_BYTES):
    """A query's rows as a file another PostgreSQL loads (inside a transaction, for the cursor):
    copy: a psql script as pg_dump writes it (optional CREATE TABLE, COPY ... FROM stdin, the rows in COPY's text format from PostgreSQL itself, \\.); psql -f file.sql loads it;
    insert: the same with multi-row INSERT statements (PGWEB_INSERT_ROWS a statement), which any SQL client runs; jsonl: one JSON object a line (row_to_json).
    Columns keep the query's names (a repeated name gets _2, _3) and types (format_type without length, so every value fits); constraints and indexes are not part of a result."""
    statement = await conn.prepare(f"SELECT * FROM ({body}\n) AS pgweb_query", timeout=timeout_sec)  # noqa: S608 - SQL console by design
    attrs = statement.get_attributes()
    if not attrs: raise Exception("query returned no columns")
    if file_format == "jsonl":
        lines = []
        async for record in conn.cursor(f"SELECT row_to_json(pgweb_query)::text FROM ({body}\n) AS pgweb_query", prefetch=2000, timeout=timeout_sec):  # noqa: S608
            lines.append(record[0])
            if len(lines) >= 2000: yield ("\n".join(lines) + "\n").encode(); lines = []
        if lines: yield ("\n".join(lines) + "\n").encode()
        return
    names, seen = [], set()
    for attr in attrs:
        name = base = attr.name or "column"
        number = 1
        while name in seen: number += 1; name = f"{base}_{number}"
        seen.add(name); names.append(name)
    types = [row[0] for row in await conn.fetch(PGWEB_DUMP_TYPE_SQL, [attr.type.oid for attr in attrs], timeout=timeout_sec)]
    target, columns = func_pgweb_dump_target(table_name=table_name), ", ".join(func_pgweb_ident(parts=[name]) for name in names)
    head = [f"-- PostgreSQL data from pgweb, {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}", "-- Load it with: psql -d <database> -f <this file>",
            "SET client_encoding = 'UTF8';", "SET standard_conforming_strings = on;", ""]
    if is_create: head += [f"CREATE TABLE {target} (", ",\n".join(f"    {func_pgweb_ident(parts=[name])} {kind}" for name, kind in zip(names, types, strict=True)), ");", ""]
    if file_format == "copy":
        yield ("\n".join(head) + f"\nCOPY {target} ({columns}) FROM stdin;\n").encode()
        async for chunk in func_pgweb_copy_chunks(conn=conn, body=body, timeout_sec=timeout_sec, chunk_bytes=chunk_bytes, copy_format="text"): yield chunk
        yield b"\\.\n"
        return
    yield ("\n".join(head) + "\n").encode()
    aliases = ", ".join(func_pgweb_ident(parts=[f"c{index}"]) for index in range(len(attrs)))    # by position: a result may repeat a name
    def as_text(index, oid):    # char(n) keeps its padding (::text trims it); NULL stays NULL
        column = func_pgweb_ident(parts=[f"c{index}"])
        return f"CASE WHEN {column} IS NULL THEN NULL ELSE concat({column}) END" if oid == 1042 else f"{column}::text"
    values = ", ".join(as_text(index, attr.type.oid) for index, attr in enumerate(attrs))
    literal = lambda value: "NULL" if value is None else "'" + value.replace("'", "''") + "'"    # every value as PostgreSQL writes it as text; the column's type reads it back
    statement_head, batch, size = f"INSERT INTO {target} ({columns}) VALUES\n", [], 0
    out = []
    async for record in conn.cursor(f"SELECT {values} FROM ({body}\n) AS pgweb_query({aliases})", prefetch=2000, timeout=timeout_sec):  # noqa: S608
        batch.append("(" + ", ".join(literal(value) for value in record.values()) + ")")
        if len(batch) >= PGWEB_INSERT_ROWS:
            out.append(statement_head + ",\n".join(batch) + ";\n"); batch = []
            size += len(out[-1])
            if size >= chunk_bytes: yield "".join(out).encode(); out, size = [], 0
    if batch: out.append(statement_head + ",\n".join(batch) + ";\n")
    if out: yield "".join(out).encode()

async def func_pgweb_stream(*, pool: asyncpg.Pool, sql: str, is_confirmed: bool = False, is_read_only: bool = False, timeout_sec: int = 300,
                            file_format: str = "csv", table_name: str = None, is_create: bool = True) -> Any:
    """Stream every row returned by one query without buffering the result set, its errors raised before the download starts. file_format: csv, or copy / insert / jsonl
    (func_pgweb_dump_chunks: files another PostgreSQL loads; SQL that reads rows only).
    SQL that reads rows goes through COPY (func_pgweb_copy_chunks; 1M rows 1.7 vs 10.2 s through Python), values in PostgreSQL's text format (arrays {a,b}, booleans t/f, NULL empty, an empty string "");
    other row-returning SQL (INSERT ... RETURNING, SHOW, EXPLAIN) is prepared and read through a cursor into Python's csv. Read-only mode as in func_pgweb_query."""
    func_pgweb_write_check(sql=sql, is_confirmed=is_confirmed, is_read_only=is_read_only)
    if file_format not in PGWEB_STREAM_FORMATS: raise Exception(f"unknown file format: {file_format}")
    body = func_pgweb_select_body(sql=sql)
    if file_format != "csv" and body is None: raise Exception("SQL dumps and JSON Lines need SQL that reads rows (SELECT, WITH, VALUES or TABLE)")
    read_only_tx = bool(is_read_only) and not getattr(pool, "atom_read_only", False)

    async def _iter():
        async with func_postgres_acquire_clean(client_postgres=pool) as conn:
            if file_format != "csv":
                async with conn.transaction(readonly=bool(is_read_only)):
                    async for chunk in func_pgweb_dump_chunks(conn=conn, body=body, file_format=file_format, table_name=table_name, is_create=bool(is_create), timeout_sec=timeout_sec): yield chunk
                return
            if body is not None:
                is_started = False
                try:
                    async with conn.transaction(readonly=True) if read_only_tx else nullcontext():
                        async for chunk in func_pgweb_copy_chunks(conn=conn, body=body, timeout_sec=timeout_sec):
                            is_started = True
                            yield chunk
                    return
                except PGWEB_WRAP_ERRORS:
                    if is_started: raise
            async with conn.transaction(readonly=bool(is_read_only)):
                await conn.execute(f"SET LOCAL statement_timeout = '{int(timeout_sec) * 1000}ms'")
                try: statement = await conn.prepare(sql, timeout=timeout_sec)
                except Exception as exc:
                    if "multiple commands" in str(exc).lower(): raise Exception("stream supports one row-returning statement") from exc
                    raise
                columns = [attr.name for attr in statement.get_attributes()]
                if not columns: raise Exception("query returned no downloadable rows")
                buffer = io.StringIO()
                writer = csv.writer(buffer)
                writer.writerow(columns)
                async for record in statement.cursor(prefetch=1000, timeout=timeout_sec):
                    writer.writerow([func_pgweb_jsonable(value=value) for value in record.values()])
                    if buffer.tell() >= CHUNK_BYTES:
                        yield buffer.getvalue().encode("utf-8")
                        buffer.seek(0); buffer.truncate(0)
                if buffer.tell(): yield buffer.getvalue().encode("utf-8")

    generator = _iter()
    header = await generator.__anext__()    # the first rows: a bad query is answered as an error, not as a broken download

    async def _all():
        try:
            yield header
            async for chunk in generator: yield chunk
        finally:
            await generator.aclose()
    return _all()

async def func_pgweb_editable_table(*, pool: asyncpg.Pool, table: str, pk_value: Any, column: str = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Checks shared by cell edits and row deletes: not read-only, a real table with a single-column primary key, a key value the browser sent exactly, and (for edits) an editable column."""
    if is_read_only: raise Exception("read-only mode: turn it off to change data")
    if isinstance(pk_value, bool) or pk_value in (None, ""): raise Exception("primary key value is required")
    if isinstance(pk_value, (int, float)) and abs(pk_value) > 9007199254740991: raise Exception("this row's key is too large for the browser to send exactly; use the SQL runner")
    func_pgweb_ident(parts=[table])
    if column is not None: func_pgweb_ident(parts=[column])
    info = await pool.fetchrow("""
        SELECT c.relkind::text AS relkind, k.pk, k.pk_type,
               format_type(a.atttypid, a.atttypmod) AS column_type, a.attidentity::text AS attidentity, a.attgenerated::text AS attgenerated, t.typcategory::text AS typcategory
        FROM pg_class c
        LEFT JOIN LATERAL (SELECT pa.attname AS pk, format_type(pa.atttypid, pa.atttypmod) AS pk_type
                           FROM pg_index i JOIN pg_attribute pa ON pa.attrelid = i.indrelid AND pa.attnum = i.indkey[0]
                           WHERE i.indrelid = c.oid AND i.indisprimary AND i.indnkeyatts = 1) k ON true
        LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = $2 AND a.attnum > 0 AND NOT a.attisdropped
        LEFT JOIN pg_type t ON t.oid = a.atttypid
        WHERE c.oid = $1::regclass""", func_pgweb_regclass(table=table), column, timeout=timeout_sec)
    if not info or info["relkind"] not in ("r", "p"): raise Exception("only tables can be changed here")
    if not info["pk"]: raise Exception("this needs a single-column primary key; use the SQL runner")
    if column is not None:
        if not info["column_type"]: raise Exception(f"unknown column: {column}")
        if column == info["pk"]: raise Exception("the primary key column cannot be edited here")
        if info["attgenerated"] or info["attidentity"]: raise Exception("generated and identity columns cannot be edited")
    return dict(info)

def func_pgweb_same_value(*, loaded: Any, original: Any) -> bool:
    """Compare a value as the page received it (same JSON encoding) with what the page sent back; numbers compare by value."""
    if loaded == original: return True
    if isinstance(loaded, (int, float)) and isinstance(original, (int, float)) and not isinstance(loaded, bool) and not isinstance(original, bool): return float(loaded) == float(original)
    return False

async def func_pgweb_password(*, value: Any, is_hash: bool, client_password_hasher: Any) -> str:
    """users.password as it is stored: Atom's argon2 hash of the value (is_hash), or, with is_hash off, only a value that already is an argon2 hash, so a plain password is never stored."""
    if is_hash:
        if not client_password_hasher: raise Exception("password hashing is unavailable")
        return await asyncio.to_thread(client_password_hasher.hash, str(value or ""))
    if not str(value or "").startswith("$argon2"): raise Exception("with hashing off, paste an existing argon2 hash ($argon2…); a plain password is never stored")
    return str(value)

async def func_pgweb_insert_row(*, pool: asyncpg.Pool, table: str, values: dict = None, is_hash: bool = True, client_password_hasher: Any = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Add one row and return it. values is {column: text or None}: PostgreSQL converts each text to the column's type (arrays as '{a,b}', bytea as '\\x0a1b'),
    None is NULL, and a column left out gets its default (or NULL). Generated and identity-always columns are refused; users.password is hashed as in update_cell."""
    if is_read_only: raise Exception("read-only mode: turn it off to change data")
    values = values or {}
    if not isinstance(values, dict): raise Exception("values must be an object of column: value")
    func_pgweb_ident(parts=[table])
    for column in values: func_pgweb_ident(parts=[column])
    catalog = await pool.fetch("""
        SELECT c.relkind::text AS relkind, a.attname AS name, format_type(a.atttypid, a.atttypmod) AS type, a.attidentity::text AS attidentity, a.attgenerated::text AS attgenerated
        FROM pg_class c LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
        WHERE c.oid = $1::regclass""", func_pgweb_regclass(table=table), timeout=timeout_sec)
    if not catalog or catalog[0]["relkind"] not in ("r", "p"): raise Exception("rows can be created only in tables")
    columns = {row["name"]: row for row in catalog if row["name"]}
    for column in values:
        if column not in columns: raise Exception(f"unknown column: {column}")
        if columns[column]["attgenerated"] or columns[column]["attidentity"] == "a": raise Exception(f"{column} is filled by the database and cannot be set")
    values = dict(values)
    if table == "users" and values.get("password") not in (None, ""):
        values["password"] = await func_pgweb_password(value=values["password"], is_hash=is_hash, client_password_hasher=client_password_hasher)
    table_sql, names = func_pgweb_ident(parts=["public", table]), list(values)
    if names:
        cols_sql = ", ".join(func_pgweb_ident(parts=[name]) for name in names)
        values_sql = ", ".join(f"(${i}::text)::{columns[name]['type']}" for i, name in enumerate(names, 1))
        sql, args = f"INSERT INTO {table_sql} ({cols_sql}) VALUES ({values_sql}) RETURNING *", [None if values[name] is None else str(values[name]) for name in names]  # noqa: S608 - identifiers via func_pgweb_ident, types from pg_catalog, values as parameters
    else:
        sql, args = f"INSERT INTO {table_sql} DEFAULT VALUES RETURNING *", []  # noqa: S608 - identifier via func_pgweb_ident
    return func_pgweb_pack(records=await pool.fetch(sql, *args, timeout=timeout_sec))

async def func_pgweb_update_cell(*, pool: asyncpg.Pool, table: str, column: str, pk_value: Any, original: Any = None, value: Any = None, is_null: bool = False, is_default: bool = False,
                                 is_hash: bool = True, client_password_hasher: Any = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Change one cell, finding the row by its single-column primary key; returns the updated row. The value is text that PostgreSQL converts to the column's type
    (arrays as '{a,b}', bytea as '\\x0a1b'); is_null sets NULL, is_default the column's default. users.password is saved as Atom's argon2 hash (is_hash, the default),
    or, with is_hash off, only a value that already is an argon2 hash, so a plain password is never stored.

    The row is locked and the cell compared with the value the page loaded, so a change made meanwhile is never overwritten;
    any update that would not change exactly one row is rolled back.
    """
    if table == "users" and column == "password" and not is_null and not is_default:
        value = await func_pgweb_password(value=value, is_hash=is_hash, client_password_hasher=client_password_hasher)
    info = await func_pgweb_editable_table(pool=pool, table=table, pk_value=pk_value, column=column, is_read_only=is_read_only, timeout_sec=timeout_sec)
    table_sql, column_sql, pk_sql = func_pgweb_ident(parts=["public", table]), func_pgweb_ident(parts=[column]), func_pgweb_ident(parts=[info["pk"]])
    pk_cast, column_cast = info["pk_type"], info["column_type"]
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow(f"SELECT {column_sql} AS value FROM {table_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} FOR UPDATE", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, types from pg_catalog
        if current is None: raise Exception("row not found: it was deleted or its key changed; reload the rows")
        if not func_pgweb_same_value(loaded=orjson.loads(func_pgweb_orjson_dumps(payload={"value": current["value"]}))["value"], original=original): raise Exception("this cell changed since the rows were loaded; reload and try again")
        set_sql = "NULL" if is_null else "DEFAULT" if is_default else f"($2::text)::{column_cast}"
        args = [str(pk_value)] + ([] if is_null or is_default else ["" if value is None else str(value)])
        records = await conn.fetch(f"UPDATE {table_sql} SET {column_sql} = {set_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} RETURNING *", *args, timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, types from pg_catalog, values as parameters
        if len(records) != 1: raise Exception(f"expected to change 1 row, would change {len(records)}; nothing was saved")
    return func_pgweb_pack(records=records)

async def func_pgweb_delete_row(*, pool: asyncpg.Pool, table: str, pk_value: Any, original: dict = None, is_read_only: bool = False, timeout_sec: int = 30) -> dict:
    """Delete one row, found by its single-column primary key, only if it still matches the row the page showed (original: {column: value}).

    The row is locked first; a row changed meanwhile is refused, and any delete that would not remove exactly one row is rolled back.
    """
    info = await func_pgweb_editable_table(pool=pool, table=table, pk_value=pk_value, is_read_only=is_read_only, timeout_sec=timeout_sec)
    if not isinstance(original, dict) or not original: raise Exception("the row as shown is required, to check it did not change")
    table_sql, pk_sql, pk_cast = func_pgweb_ident(parts=["public", table]), func_pgweb_ident(parts=[info["pk"]]), info["pk_type"]
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow(f"SELECT * FROM {table_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} FOR UPDATE", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, type from pg_catalog
        if current is None: raise Exception("row not found: it was already deleted or its key changed; reload the rows")
        loaded = orjson.loads(func_pgweb_orjson_dumps(payload=dict(current)))
        if set(loaded) != set(original) or not all(func_pgweb_same_value(loaded=loaded[key], original=original[key]) for key in loaded): raise Exception("this row changed since it was loaded; reload and try again")
        records = await conn.fetch(f"DELETE FROM {table_sql} WHERE {pk_sql} = ($1::text)::{pk_cast} RETURNING {pk_sql}", str(pk_value), timeout=timeout_sec)  # noqa: S608 - identifiers via func_pgweb_ident, type from pg_catalog
        if len(records) != 1: raise Exception(f"expected to delete 1 row, would delete {len(records)}; nothing was deleted")
    return {"deleted": 1}

async def func_pgweb_detail(*, pool: asyncpg.Pool, table: str, part: str, timeout_sec: int = 30) -> dict:
    """Read one lazily loaded public-table detail."""
    if not table: raise Exception("table is required")
    schema, reg = "public", func_pgweb_regclass(table=table)
    if part == "overview": query, args = """
        SELECT n.nspname AS schema, pg_get_userbyid(c.relowner) AS owner,
               CASE c.relkind WHEN 'r' THEN 'Table' WHEN 'p' THEN 'Partitioned table'
                 WHEN 'v' THEN 'View' WHEN 'm' THEN 'Materialized view' WHEN 'f' THEN 'Foreign table'
                 ELSE c.relkind::text END AS kind,
               c.reltuples::bigint AS estimated_rows,
               to_char((pg_table_size(c.oid))/1048576.0, CASE WHEN (pg_table_size(c.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS table_size,
               to_char((pg_indexes_size(c.oid))/1048576.0, CASE WHEN (pg_indexes_size(c.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS index_size,
               to_char((pg_total_relation_size(c.oid))/1048576.0, CASE WHEN (pg_total_relation_size(c.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS total_size,
               COALESCE(ts.spcname, 'pg_default') AS tablespace,
               CASE c.relpersistence WHEN 'p' THEN 'Permanent' WHEN 'u' THEN 'Unlogged' WHEN 't' THEN 'Temporary' END AS persistence,
               CASE WHEN c.relrowsecurity THEN CASE WHEN c.relforcerowsecurity THEN 'Forced' ELSE 'Enabled' END ELSE 'Disabled' END AS rls,
               obj_description(c.oid, 'pg_class') AS comment
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_tablespace ts ON ts.oid = c.reltablespace
        WHERE c.oid = $1::regclass""", (reg,)
    elif part == "indexes": query, args = """
        SELECT idx.relname AS name, am.amname AS method,
               (SELECT string_agg(pg_get_indexdef(i.indexrelid, n, true), ', ' ORDER BY n)
                FROM generate_series(1, i.indnkeyatts) n) AS columns,
               i.indisunique AS is_unique, i.indisprimary AS is_primary,
               to_char((pg_relation_size(idx.oid))/1048576.0, CASE WHEN (pg_relation_size(idx.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS size,
               pg_get_expr(i.indpred, i.indrelid) AS predicate,
               pg_get_indexdef(i.indexrelid, 0, true) AS def
        FROM pg_index i JOIN pg_class idx ON idx.oid = i.indexrelid
        JOIN pg_am am ON am.oid = idx.relam
        WHERE i.indrelid = $1::regclass ORDER BY idx.relname""", (reg,)
    elif part == "constraints": query, args = """
        SELECT con.conname AS name,
               CASE con.contype WHEN 'p' THEN 'Primary key' WHEN 'f' THEN 'Foreign key' WHEN 'u' THEN 'Unique'
                 WHEN 'c' THEN 'Check' WHEN 'x' THEN 'Exclude' ELSE con.contype::text END AS kind,
               (SELECT string_agg(a.attname, ', ' ORDER BY keys.ord)
                FROM unnest(con.conkey) WITH ORDINALITY keys(attnum, ord)
                JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = keys.attnum) AS columns,
               CASE WHEN con.contype = 'f' THEN con.confrelid::regclass::text || ' (' ||
                 (SELECT string_agg(a.attname, ', ' ORDER BY keys.ord)
                  FROM unnest(con.confkey) WITH ORDINALITY keys(attnum, ord)
                  JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = keys.attnum) || ')' END AS reference,
               con.condeferrable AS deferrable, con.convalidated AS validated,
               pg_get_constraintdef(con.oid) AS def
        FROM pg_constraint con WHERE con.conrelid = $1::regclass AND con.contype <> 'n'
        ORDER BY con.contype, con.conname""", (reg,)
    elif part == "statistics": query, args = """
        SELECT COALESCE(s.seq_scan, 0) AS seq_scan, COALESCE(s.idx_scan, 0) AS idx_scan,
               COALESCE(s.n_live_tup, 0) AS live_rows, COALESCE(s.n_dead_tup, 0) AS dead_rows,
               COALESCE(s.n_tup_ins, 0) AS inserts, COALESCE(s.n_tup_upd, 0) AS updates,
               COALESCE(s.n_tup_del, 0) AS deletes, COALESCE(s.n_tup_hot_upd, 0) AS hot_updates,
               s.last_vacuum::text, s.last_autovacuum::text, s.last_analyze::text, s.last_autoanalyze::text,
               COALESCE(io.heap_blks_hit, 0) AS heap_hits, COALESCE(io.heap_blks_read, 0) AS heap_reads,
               COALESCE(io.idx_blks_hit, 0) AS index_hits, COALESCE(io.idx_blks_read, 0) AS index_reads
        FROM pg_stat_user_tables s
        LEFT JOIN pg_statio_user_tables io ON io.relid = s.relid
        WHERE s.relid = $1::regclass""", (reg,)
    elif part == "ddl": query, args = """
        WITH relation AS (
          SELECT c.oid, c.relkind, n.nspname AS schema_name, c.relname
          FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE c.oid = $1::regclass
        ), column_lines AS (
          SELECT string_agg(format('%I %s%s%s', a.attname, format_type(a.atttypid, a.atttypmod),
                   CASE WHEN a.attidentity = 'a' THEN ' GENERATED ALWAYS AS IDENTITY'
                        WHEN a.attidentity = 'd' THEN ' GENERATED BY DEFAULT AS IDENTITY'
                        WHEN a.attgenerated = 's' THEN format(' GENERATED ALWAYS AS (%s) STORED', pg_get_expr(ad.adbin, ad.adrelid))
                        WHEN ad.adbin IS NOT NULL THEN ' DEFAULT ' || pg_get_expr(ad.adbin, ad.adrelid) ELSE '' END,
                   CASE WHEN a.attnotnull THEN ' NOT NULL' ELSE '' END), E',\n  ' ORDER BY a.attnum) AS lines
          FROM relation r JOIN pg_attribute a ON a.attrelid = r.oid
          LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
          WHERE a.attnum > 0 AND NOT a.attisdropped
        ), constraint_lines AS (
          SELECT string_agg(format('CONSTRAINT %I %s', con.conname, pg_get_constraintdef(con.oid, true)), E',\n  ' ORDER BY con.conname) AS lines
          FROM relation r JOIN pg_constraint con ON con.conrelid = r.oid WHERE con.contype <> 'n'
        ), statements AS (
          SELECT 1 AS ord, 'Relation'::text AS kind, r.relname AS name,
                 CASE WHEN r.relkind = 'v' THEN format('CREATE VIEW %I.%I AS\n%s;', r.schema_name, r.relname, pg_get_viewdef(r.oid, true))
                      WHEN r.relkind = 'm' THEN format('CREATE MATERIALIZED VIEW %I.%I AS\n%s;', r.schema_name, r.relname, pg_get_viewdef(r.oid, true))
                      ELSE format('CREATE TABLE %I.%I (\n  %s%s\n);', r.schema_name, r.relname, COALESCE(c.lines, ''),
                                  CASE WHEN k.lines IS NULL THEN '' ELSE E',\n  ' || k.lines END) END AS sql
          FROM relation r CROSS JOIN column_lines c CROSS JOIN constraint_lines k
          UNION ALL
          SELECT 2, 'Index', idx.relname, pg_get_indexdef(i.indexrelid, 0, true) || ';'
          FROM relation r JOIN pg_index i ON i.indrelid = r.oid JOIN pg_class idx ON idx.oid = i.indexrelid
          WHERE NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = i.indexrelid)
          UNION ALL
          SELECT 3, 'Trigger', t.tgname, pg_get_triggerdef(t.oid, true) || ';'
          FROM relation r JOIN pg_trigger t ON t.tgrelid = r.oid WHERE NOT t.tgisinternal
        ) SELECT kind, name, sql FROM statements ORDER BY ord, name""", (reg,)
    elif part == "triggers": query, args = """
        SELECT t.tgname AS name,
               CASE WHEN (t.tgtype & 64) <> 0 THEN 'Instead of' WHEN (t.tgtype & 2) <> 0 THEN 'Before' ELSE 'After' END AS timing,
               concat_ws(', ', CASE WHEN (t.tgtype & 4) <> 0 THEN 'Insert' END,
                 CASE WHEN (t.tgtype & 16) <> 0 THEN 'Update' END,
                 CASE WHEN (t.tgtype & 8) <> 0 THEN 'Delete' END,
                 CASE WHEN (t.tgtype & 32) <> 0 THEN 'Truncate' END) AS events,
               CASE WHEN (t.tgtype & 1) <> 0 THEN 'Row' ELSE 'Statement' END AS level,
               p.proname AS function,
               CASE t.tgenabled WHEN 'O' THEN 'Enabled' WHEN 'D' THEN 'Disabled' WHEN 'R' THEN 'Replica' WHEN 'A' THEN 'Always' END AS enabled,
               pg_get_expr(t.tgqual, t.tgrelid) AS condition, pg_get_triggerdef(t.oid) AS def
        FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgrelid = $1::regclass AND NOT t.tgisinternal ORDER BY t.tgname""", (reg,)
    elif part == "policies": query, args = "SELECT policyname AS name, permissive AS mode, cmd AS kind, COALESCE(array_to_string(roles, ', '), '') AS roles, COALESCE(qual, '') AS using_expr, COALESCE(with_check, '') AS check_expr FROM pg_policies WHERE schemaname = $1 AND tablename = $2 ORDER BY policyname", (schema, table)
    elif part == "privileges": query, args = """
        SELECT grantee, string_agg(privilege_type, ', ' ORDER BY privilege_type) AS privileges,
               grantor, CASE WHEN bool_or(is_grantable = 'YES') THEN 'Yes' ELSE 'No' END AS grantable
        FROM information_schema.role_table_grants
        WHERE table_schema = $1 AND table_name = $2
        GROUP BY grantee, grantor ORDER BY grantee, grantor""", (schema, table)
    elif part == "partitions": query, args = """
        SELECT n.nspname AS schema, c.relname AS name, pg_get_expr(c.relpartbound, c.oid, true) AS bound,
               c.reltuples::bigint AS estimated_rows, to_char((pg_total_relation_size(c.oid))/1048576.0, CASE WHEN (pg_total_relation_size(c.oid)) < 10485760 THEN 'FM999,999,990.00' ELSE 'FM999,999,990.0' END) || ' MB' AS size,
               COALESCE(ts.spcname, 'pg_default') AS tablespace
        FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace LEFT JOIN pg_tablespace ts ON ts.oid = c.reltablespace
        WHERE i.inhparent = $1::regclass ORDER BY n.nspname, c.relname""", (reg,)
    elif part == "dependencies": query, args = """
        SELECT DISTINCT kind, name, relationship FROM (
          SELECT 'View'::text AS kind, nv.nspname || '.' || v.relname AS name, 'References this table'::text AS relationship
          FROM pg_depend d JOIN pg_rewrite rw ON rw.oid = d.objid JOIN pg_class v ON v.oid = rw.ev_class
          JOIN pg_namespace nv ON nv.oid = v.relnamespace
          WHERE d.refobjid = $1::regclass AND v.oid <> d.refobjid AND v.relkind IN ('v','m')
          UNION ALL
          SELECT 'Foreign key', con.conrelid::regclass::text || '.' || con.conname, 'References this table'
          FROM pg_constraint con WHERE con.confrelid = $1::regclass
          UNION ALL
          SELECT 'Sequence', ns.nspname || '.' || seq.relname, 'Owned by this table'
          FROM pg_depend d JOIN pg_class seq ON seq.oid = d.objid AND seq.relkind = 'S'
          JOIN pg_namespace ns ON ns.oid = seq.relnamespace
          WHERE d.refobjid = $1::regclass AND d.deptype IN ('a','i')
        ) deps ORDER BY kind, name""", (reg,)
    else: raise Exception(f"invalid part: {part}")
    return {"rows": [dict(row) for row in await pool.fetch(query, *args, timeout=timeout_sec)]}

async def func_pgweb_health(*, pool: asyncpg.Pool, long_query_sec: int = 5, idle_transaction_sec: int = 60, top: int = 50, timeout_sec: int = 20) -> dict:
    """The health of the connected database, then the server it is on, as far as its login may see (PostgreSQL decides: another user's sessions show no state or query without pg_read_all_stats or pg_monitor,
    a database it may not open shows no size). This database: the upgrade check Monitor gives for its master (func_monitor_database_upgrade) over its own counters (connections and write load are the
    server's, which it shares), its queries running over long_query_sec, sessions idle in a transaction over idle_transaction_sec, and blocked queries. The server: every database's counters
    and connections by database and state (checkpoints only date the counters).
    One read-only transaction with a statement timeout, so it never changes or holds up the server."""
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = {int(timeout_sec * 1000)}")
        server = dict(await conn.fetchrow("""
            SELECT current_database() AS database, current_setting('server_version_num')::int AS version_num, host(inet_server_addr()) AS host,
                   (SELECT count(*) FROM pg_stat_activity) AS connections, current_setting('max_connections')::int AS max_connections""", timeout=timeout_sec))
        databases = await conn.fetch("""
            SELECT d.datname AS name, CASE WHEN has_database_privilege(d.datname, 'CONNECT') THEN pg_database_size(d.datname) END AS size_bytes, s.numbackends AS connections,
                   s.xact_commit + s.xact_rollback AS transactions, round(100.0 * s.xact_rollback / nullif(s.xact_commit + s.xact_rollback, 0), 2)::float AS rollback_percent,
                   round(100.0 * s.blks_hit / nullif(s.blks_hit + s.blks_read, 0), 2)::float AS cache_hit_percent, s.deadlocks, s.temp_bytes, age(d.datfrozenxid) AS xid_age
            FROM pg_database d JOIN pg_stat_database s ON s.datid = d.oid WHERE NOT d.datistemplate
            ORDER BY CASE WHEN has_database_privilege(d.datname, 'CONNECT') THEN pg_database_size(d.datname) END DESC NULLS LAST, d.datname""", timeout=timeout_sec)
        connections = await conn.fetch("""
            SELECT coalesce(datname, '(server)') AS database, coalesce(state, CASE WHEN backend_type IS NULL OR backend_type = 'client backend' THEN 'hidden' ELSE 'background' END) AS state, count(*) AS connections, max(extract(epoch FROM now() - state_change))::bigint AS longest_sec
            FROM pg_stat_activity GROUP BY 1, 2 ORDER BY 3 DESC, 1""", timeout=timeout_sec)
        long_queries = await conn.fetch("""
            SELECT datname AS database, usename AS user_name, pid, extract(epoch FROM now() - query_start)::bigint AS running_sec, wait_event_type || ':' || wait_event AS waiting_on, left(query, 500) AS query
            FROM pg_stat_activity WHERE datname = current_database() AND state = 'active' AND pid <> pg_backend_pid() AND query_start < now() - make_interval(secs => $1) ORDER BY query_start LIMIT $2""", long_query_sec, top, timeout=timeout_sec)
        idle_transactions = await conn.fetch("""
            SELECT datname AS database, usename AS user_name, pid, extract(epoch FROM now() - state_change)::bigint AS idle_sec, left(query, 500) AS last_query
            FROM pg_stat_activity WHERE datname = current_database() AND state LIKE 'idle in transaction%' AND state_change < now() - make_interval(secs => $1) ORDER BY state_change LIMIT $2""", idle_transaction_sec, top, timeout=timeout_sec)
        blocked = await conn.fetch("""
            SELECT a.datname AS database, a.pid AS blocked_pid, extract(epoch FROM now() - a.query_start)::bigint AS waiting_sec, b.pid AS blocker_pid, b.usename AS blocker_user, b.state AS blocker_state, left(a.query, 500) AS blocked_query
            FROM pg_stat_activity a CROSS JOIN LATERAL unnest(pg_blocking_pids(a.pid)) AS x(pid) JOIN pg_stat_activity b ON b.pid = x.pid WHERE a.datname = current_database() ORDER BY waiting_sec DESC LIMIT $1""", top, timeout=timeout_sec)
        # checkpoints moved from pg_stat_bgwriter to pg_stat_checkpointer in PostgreSQL 17
        checkpoints = dict(await conn.fetchrow("""
            SELECT num_timed AS timed, num_requested AS requested, buffers_written * current_setting('block_size')::bigint AS written_by_checkpoints_bytes, NULL::bigint AS written_by_queries_bytes, stats_reset FROM pg_stat_checkpointer"""
            if server["version_num"] >= 170000 else """
            SELECT checkpoints_timed AS timed, checkpoints_req AS requested, buffers_checkpoint * current_setting('block_size')::bigint AS written_by_checkpoints_bytes,
                   buffers_backend * current_setting('block_size')::bigint AS written_by_queries_bytes, stats_reset FROM pg_stat_bgwriter""", timeout=timeout_sec))
        # the upgrade check over this database: its own reads, spills and deadlocks since its reset
        stats = dict(await conn.fetchrow("""
            SELECT sum(blks_hit)::bigint AS blks_hit, sum(blks_read)::bigint AS blks_read, sum(temp_bytes)::bigint AS temp_bytes, sum(deadlocks)::bigint AS deadlocks,
                   coalesce(min(stats_reset), $1, pg_postmaster_start_time()) AS stats_reset, extract(epoch FROM now() - coalesce(min(stats_reset), $1, pg_postmaster_start_time()))::float AS stats_age_sec,
                   pg_size_bytes(current_setting('shared_buffers')) AS shared_buffers_bytes, pg_size_bytes(current_setting('work_mem')) AS work_mem_bytes, current_setting('server_version_num')::int AS version_num
            FROM pg_stat_database WHERE datname = current_database()""", checkpoints["stats_reset"], timeout=timeout_sec))    # counters never reset run since the cluster's stats began, which the checkpoint counters' reset dates (a restart keeps them)
        wal = await func_monitor_wal_read(conn=conn, version_num=server["version_num"], timeout_sec=timeout_sec)
    info = {"name": server["database"], "host": server["host"], "size_bytes": next((row["size_bytes"] for row in databases if row["name"] == server["database"]), None), "connections": server["connections"], "max_connections": server["max_connections"]}
    upgrade = func_monitor_database_upgrade(info=info, stats=stats, wal=wal)
    for signal in upgrade["signals"]:
        if signal["name"] == "Data size": signal["detail"] = ""    # growth needs the tables' history
        if signal["name"] in ("Connections", "Write load"): signal["detail"] = "whole server"    # shared by every database on it
    upgrade["request"] = (f"PostgreSQL server {server['host'] or 'on a local socket'} needs an upgrade (from Atom PgWeb database health, database {server['database']}, {upgrade['window']}):\n" + "\n".join(f"- {action}" for action in upgrade["actions"])) if upgrade["actions"] else ""
    return {"server": server, "databases": [dict(row) for row in databases], "connections": [dict(row) for row in connections], "long_queries": [dict(row) for row in long_queries],
            "idle_transactions": [dict(row) for row in idle_transactions], "blocked": [dict(row) for row in blocked], "upgrade": upgrade,
            "limits": {"long_query_sec": long_query_sec, "idle_transaction_sec": idle_transaction_sec}}

async def func_pgweb(*, app_state: State, action: str, **params) -> dict:
    """Dispatch pgweb actions through focused app-state handlers."""
    client_postgres_pgweb = app_state.client_postgres_pgweb
    if action == "connect": return await app_state.func_pgweb_connect(client_postgres_pgweb=client_postgres_pgweb, **params)
    if action == "disconnect": return await app_state.func_pgweb_disconnect(client_postgres_pgweb=client_postgres_pgweb)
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
    handlers = {"schema": app_state.func_pgweb_schema, "info": app_state.func_pgweb_info,
                "catalog": app_state.func_pgweb_catalog, "rows": app_state.func_pgweb_rows, "row": app_state.func_pgweb_row,
                "query": app_state.func_pgweb_query, "detail": app_state.func_pgweb_detail, "health": app_state.func_pgweb_health, "update_cell": app_state.func_pgweb_update_cell, "insert_row": app_state.func_pgweb_insert_row, "delete_row": app_state.func_pgweb_delete_row}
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
